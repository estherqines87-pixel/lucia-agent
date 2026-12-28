// 通知中心呈现层——前端兜底。后端 poc_pharma/shared/notify_format.py 是同款主实现（写入处+读取处都已清洗并给出结构化字段）；
// 这里只在**后端没给 title/kind**（客户机旧后端 / 重做前落的历史脏数据）时按同一套规则现算。两边规则改一处必须同步另一
// 处（行为锁 test_notify_center_redo.py 静态核对关键规则都在）。
//
// 清洗：① 去 markdown ② 去 emoji ③ 去 AI 客套与落款 ④ <UNKNOWN>/空客户名→未命名客户 ⑤ 去操作说明（换成按钮）

export type NotifyKind = "approval" | "price" | "flow" | "system";
export type NotifyView = {
  id: number; ts: number; title: string; summary: string; body: string;
  kind: NotifyKind; agent: string; target: string; ticket: number; actionable: boolean;
  unread: boolean; stale: boolean;
};

const AGENT_NAMES: Record<string, string> = {
  orchestrator: "Nova", nova: "Nova", "中控": "Nova",
  sales: "Aria", aria: "Aria", client: "Iris", iris: "Iris",
  cockpit: "Atlas", atlas: "Atlas", concierge: "Ann", ann: "Ann",
  secretary: "Esther", esther: "Esther",
  argus: "Argus",   // 安全值守（第 7 位同事·只对老板·与后端 notify_format 同步）
  content_pub: "内容中心",   // 对外发布单（不是 AI 同事·显示所在板块名·不露内部代号）
  // 价格页改价单 / 账户删除单同样显示所在板块名；通知里写的已是显示名，原样认回来（与后端同步）
  price_page: "价格管理", account: "账户管理",
  outbound: "对外发送",   // 对外发邮件 / 短信的审批单（与后端 notify_format 同步）
  open_api: "开放接口",   // 企业系统经开放接口提交的审批单（与后端 notify_format 同步）
  email: "邮件",          // 邮件通道「已起草等确认」提醒
  "内容中心": "内容中心", "价格管理": "价格管理", "账户管理": "账户管理", "对外发送": "对外发送", "开放接口": "开放接口",
};
const SYSTEM = "系统";

export function agentDisplay(raw: unknown): string {
  const s = String(raw ?? "").trim();
  if (!s) return SYSTEM;
  const k = s.toLowerCase();
  if (AGENT_NAMES[k]) return AGENT_NAMES[k];
  for (const n of ["Nova", "Aria", "Iris", "Atlas", "Ann", "Esther", "Argus"]) {
    if (new RegExp(`(?<![A-Za-z])${n}(?![A-Za-z])`).test(s)) return n;
  }
  return SYSTEM;
}

const EMOJI = /[\u{1F000}-\u{1FAFF}\u{2600}-\u{27BF}\u{2B00}-\u{2BFF}⌚⌛⌨⏏\u{23E9}-\u{23F3}\u{23F8}-\u{23FA}︎️‍⃣]+/gu;
// E2：英文 / 马来语落款「— Aria, Sales Assistant」同样去掉（与后端 notify_format._SIGNOFF 同一条）
const SIGNOFF = /[ \t　]*(?:——|—|--|－－)\s*(?:(?:[一-龥]{0,6}\s*)?(?:Nova|Aria|Iris|Atlas|Ann|Esther|中控|客户管家|销售助理|经营驾驶舱|私人秘书|小秘)[^\n]{0,6}|(?:Nova|Aria|Iris|Atlas|Ann|Esther|Argus)\s*,\s*[A-Za-z][A-Za-z .&'\-]{0,40})$/gm;
const FILLER_WHOLE = /^(好的|好嘞|收到|搞定|搞定啦|搞定了|完成啦|完成了|没问题|妥了|ok|OK|okay)[!！~～。.,，]*$/;
const FILLER_ANY = /(齐活|随时(叫|找|吩咐|告诉)我|还有(什么|啥|其他)(需要|要)|希望(对您|能)?有(帮助|用)|有(任何)?(问题|需要)随时|请(随时)?吩咐|为您效劳|乐意效劳)/;
const UNKNOWN_CUST = /客户\s*[『「“"]?\s*(?:<\s*unknown\s*>|unknown|none|null)?\s*[』」”"]/gi;
const UNKNOWN_ANY = /[『「“"]?\s*<\s*unknown\s*>\s*[』」”"]?/gi;
const HOWTO = [
  /(?:^|(?<=\n))[ \t]*处理[:：][^\n]*/g,
  /[，,；;。]?\s*(?:或)?在(?:飞书|企业微信)(?:[/／](?:飞书|企业微信))?(?:里)?直接回[「『“]?批准\s*#?\d*[」』”]?[^\n]*/g,
  /[，,；;。]?\s*(?:请)?(?:到|去)?后台[「『]管理监控\s*[→>-]+\s*待我审批[」』][^\n；;。]*[；;。]?/g,
  /[，,；;。]?\s*详情(?:请)?(?:到|见)(?:后台)?[^\n，。；;]{0,12}(?:页|飞书)[^\n，。；;]*[。]?/g,
  /(?:^|(?<=\n))[ \t]*(?:To handle|Untuk mengendalikan)[:：][^\n]*/g,   // 英文客户批第二轮：给审批人的英 / 马通知末尾那行（与后端同一条）
];

export function cleanNotifyText(raw: unknown): string {
  const src = String(raw ?? "");
  try {
    let s = src.replace(/\r\n/g, "\n");
    s = s.replace(/\[([^\]\n]+)\]\((?:https?:\/\/|\/)[^)\s]*\)/g, "$1");
    s = s.replace(/(\*\*|__|~~)/g, "").replace(/`+/g, "");
    s = s.replace(/^[ \t]{0,3}(?:#{1,6}[ \t]+|>+[ \t]*)/gm, "");
    s = s.replace(/^\s*[-*+]\s+/gm, "· ");
    s = s.replace(EMOJI, "  ");   // 双空格=软分句点（客套常跟在 emoji 后）·最后统一压空白
    s = s.replace(UNKNOWN_CUST, "未命名客户").replace(UNKNOWN_ANY, "未命名客户");
    for (const rx of HOWTO) s = s.replace(rx, "");
    s = s.replace(SIGNOFF, "");
    const parts = s.split(/(?<=[。！!？?\n，~～])|(?<= {2})/).filter(Boolean);
    const kept: string[] = [];
    for (const sent of parts) {
      const core = sent.trim().replace(/^[。！!？?~～ ]+|[。！!？?~～ ]+$/g, "");
      if (core && (FILLER_WHOLE.test(core) || FILLER_ANY.test(core))) { if (sent.endsWith("\n")) kept.push("\n"); continue; }
      kept.push(sent);
    }
    const out = tidy(kept.join(""));
    return out || tidy(s) || src.trim();   // 全是客套=保留去 markdown/emoji 后的原句
  } catch { return src.trim(); }
}

function tidy(s: string): string {
  s = s.replace(/[~～]+/g, "").replace(/｜/g, " · ").replace(/\|/g, " · ");
  s = s.replace(/[ \t　]+/g, " ").replace(/ *\n */g, "\n").replace(/\n{2,}/g, "\n");
  s = s.replace(/^[\s，,；;：:]+/, "").replace(/[，,；;：:\s]+$/, "").replace(/[，,；;]+(?=\n)/g, "");
  return s.trim();
}

const cut = (s: string, n: number) => { s = s.trim(); return s.length <= n ? s : s.slice(0, n - 1).replace(/[，,；;：: ]+$/, "") + "…"; };
const oneLine = (s: string) => {
  let out = "";
  for (const ln0 of s.split("\n")) {
    const ln = ln0.trim().replace(/^[·•]\s*/, "").trim();
    if (!ln) continue;
    if (out && !/[：:，,；;。！!？?]$/.test(out)) out += "；";
    out += ln;
  }
  return out;
};

// 英 / 马发起人的审批回执与老板那一句（后端 approval_lang）——与后端 notify_format._RX_APPR_DONE_L / _WHO_L / _KIND_L 同三条
const APPR_DONE_L = /\b(Approval|Kelulusan) #(\d+) (approved|rejected|diluluskan|ditolak)\b(?: (?:by|oleh) [^.\n]*)?\.?/;
const APPR_WHO_L = /^\s*([A-Za-z]+) (?:has carried on|telah meneruskan):\s*/;
const APPR_KIND_L = /(?<![A-Za-z])(?:Approval|Kelulusan) #\d/i;
// 给审批人的英 / 马通知（后端 approval_lang.approver_new / approver_remind / stall_digest）——与后端同三条
const NEW_APPR_L = /(?:New approval|Permohonan kelulusan baharu) #(\d+)\s*[｜|]\s*([^｜|\n]*)[｜|]\s*([^\n]*)(?:\n\s*(?:Details|Butiran)[:：]\s*([^\n]*))?/;
const APPR_REMIND_L = /(Approval|Kelulusan) #(\d+) (?:has been waiting for your decision for over a day|telah menunggu keputusan anda lebih sehari)[:：]?\s*/;
const APPR_STALL_L = /(\d+) (?:approvals? (?:have|has) been waiting for over a day|permohonan kelulusan telah menunggu lebih sehari)/;

function kindTarget(text: string): [NotifyKind, string] {
  if (text.startsWith("本次升级")) return ["system", "staff"];   // 升级提醒：系统类·去「员工与权限」（与后端 notify_format 同步）
  if (/审批/.test(text)) return ["approval", "approvals"];
  if (APPR_KIND_L.test(text)) return ["approval", "approvals"];   // E9-2：英 / 马审批回执
  if (/改价|调价|价格|活动价|协议价|正常价|价目|上下架/.test(text)) return ["price", "prices"];
  if (/长期目标/.test(text)) return ["flow", "goals"];
  if (/(?<!按)流程|项目|交付|停滞|没动/.test(text)) return ["flow", "flows"];
  if (/出片/.test(text)) return ["system", "content"];   // 本机出片：要改用服务器出片吗（去内容中心·不是去充值页）
  if (/对外客服[^\n]{0,30}(?:名额|预算)/.test(text)) return ["system", "golive"];   // 客服当日名额到顶（带「积分」也去上线页·不是去充值页）
  if (/积分|余额|充值/.test(text)) return ["system", "billing"];
  if (/员工账号|没登录|账号停用/.test(text)) return ["system", "staff"];
  return ["system", ""];
}

function genericTitle(body: string): [string, string] {
  const nl = body.indexOf("\n");
  const first = nl >= 0 ? body.slice(0, nl) : body;
  const rest = nl >= 0 ? body.slice(nl + 1) : "";
  const m = first.match(/^([^：:]{2,24})[：:]\s*(.+)$/);
  if (m && !/\d{1,2}$/.test(m[1])) return [m[1].trim(), oneLine(m[2] + (rest ? "\n" + rest : ""))];
  if (rest && first.length <= 40) return [first.replace(/[：:，,。]+$/, ""), oneLine(rest)];
  const sents = first.split(/(?<=[。！!？?；;])/);
  let head = sents[0] || first;
  if (head.length > 40) { const cm = head.split(/(?<=[，,])/); if (cm[0] && cm[0].length >= 6 && cm[0].length <= 40) head = cm[0]; }
  let tail = (first.slice(head.length) + (rest ? "\n" + rest : "")).trim();
  if (head.length > 22) {   // 标题太长：在第一个逗号处切成「短标题 + 摘要」（与后端同规则）
    const i = head.indexOf("，");   // 只认中文逗号（「12,000」里的半角逗号不切）
    if (i >= 4 && i <= 22) { tail = (head.slice(i + 1) + tail).trim(); head = head.slice(0, i); }
  }
  return [head.replace(/[，,。；;！!]+$/, ""), oneLine(tail)];
}

const PRICE_LABELS = ["正常价更新", "活动价更新", "协议价更新", "价格取消/撤回", "上下架变更", "价格变更"];

/** 原文 → 结构化（与后端 present 同规则）。绝不抛。 */
export function presentNotify(rawText: unknown, rawFrom: unknown): Omit<NotifyView, "id" | "ts" | "unread" | "stale"> {
  const raw = String(rawText ?? "");
  try {
    let body = cleanNotifyText(raw);
    let agent = agentDisplay(rawFrom);
    const argus = agent === "Argus";   // 安全值守的提醒：一律系统类、去安全值守页（与后端 notify_format 同一条规则）
    if (argus) body = body.replace(/^【Argus · 安全值守】/, "");
    let [kind, target] = kindTarget(body);
    if (argus) { kind = "system"; target = "argus"; }
    let ticket = 0, actionable = false, title = "", summary = "";
    const m = raw.replace(EMOJI, "").match(/新审批单\s*#(\d+)\s*[｜|]\s*([^｜|\n]*)[｜|]\s*([^\n]*)(?:\n\s*内容[:：]\s*([^\n]*))?/);
    const ml = m ? null : raw.replace(EMOJI, "").match(NEW_APPR_L);
    const m2 = body.match(/审批单\s*#(\d+)\s*老板已(批准|驳回)/);
    const m2l = m2 ? null : body.match(APPR_DONE_L);
    const m3 = body.match(/有\s*(\d+)\s*张审批单挂了超过一天/);
    const m4 = body.match(APPR_REMIND_L);
    const m3l = body.match(APPR_STALL_L);
    if (ml) {   // 英 / 马新单 / 上送 / 改派给审批人的那一条（与后端同规则）
      ticket = Number(ml[1]); agent = agentDisplay(ml[2]);
      const reason = cleanNotifyText(ml[3] || ""), task = cleanNotifyText(ml[4] || "");
      const en = ml[0].startsWith("New");
      title = en ? `Approval #${ticket} awaits your decision` : `Kelulusan #${ticket} menunggu keputusan anda`;
      summary = [reason, task].filter(Boolean).join(" · ");
      kind = "approval"; target = "approvals"; actionable = true;
      body = [reason, task && (en ? `Details: ${task}` : `Butiran: ${task}`)].filter(Boolean).join("\n");
    } else if (m) {
      ticket = Number(m[1]); agent = agentDisplay(m[2]);
      const reason = cleanNotifyText(m[3] || ""), task = cleanNotifyText(m[4] || "");
      title = `审批单 #${ticket} 待您批复`;
      summary = [reason, task].filter(Boolean).join(" · ");
      kind = "approval"; target = "approvals"; actionable = true;
      body = [reason, task && `内容：${task}`].filter(Boolean).join("\n");
    } else if (m2) {
      ticket = Number(m2[1]);
      title = `审批单 #${ticket} 已${m2[2] === "批准" ? "批准" : "驳回"}`;
      const who = body.match(/[，,]\s*([A-Za-z]+)\s*已继续办[:：]?\s*/);
      if (who && who.index !== undefined) { agent = agentDisplay(who[1]); summary = oneLine(body.slice(who.index + who[0].length)); }
      else summary = oneLine(body.slice((m2.index || 0) + m2[0].length).replace(/^[（(]签名[:：][^）)]*[）)][，,。]?\s*/, ""));
      kind = "approval"; target = "approvals";
    } else if (m2l) {   // E9-2：英 / 马回执与老板那一句（与后端同规则）
      ticket = Number(m2l[2]);
      const ok = m2l[3] === "approved" || m2l[3] === "diluluskan";
      title = m2l[1] === "Approval" ? `Approval #${ticket} ${ok ? "approved" : "rejected"}` : `Kelulusan #${ticket} ${ok ? "diluluskan" : "ditolak"}`;
      const rest = body.slice((m2l.index || 0) + m2l[0].length);
      const who = rest.match(APPR_WHO_L);
      if (who) { agent = agentDisplay(who[1]); summary = oneLine(rest.slice(who[0].length)); }
      else summary = oneLine(rest.replace(/^[ ,.;:—-]+/, ""));
      kind = "approval"; target = "approvals";
    } else if (m4) {   // 上级手里挂了一天（英 / 马）
      ticket = Number(m4[2]);
      title = m4[1] === "Approval" ? `Approval #${ticket} waiting over a day` : `Kelulusan #${ticket} menunggu lebih sehari`;
      summary = oneLine(body.slice((m4.index || 0) + m4[0].length));
      kind = "approval"; target = "approvals";
    } else if (m3l) {   // 老板层挂了一天的汇总（英 / 马）
      const n = Number(m3l[1]);
      title = !m3l[0].includes("permohonan") ? `${n} approval${n !== 1 ? "s" : ""} pending for over a day` : `${n} kelulusan belum diproses lebih sehari`;
      const i = body.indexOf("\n");
      summary = i >= 0 ? oneLine(body.slice(i + 1)) : "";
      kind = "approval"; target = "approvals";
      const t0 = summary.match(/#(\d+)/); ticket = t0 ? Number(t0[1]) : 0;
    } else if (m3) {
      title = `${m3[1]} 张审批单超过一天未处理`;
      const i = body.indexOf("\n");
      summary = i >= 0 ? oneLine(body.slice(i + 1)) : "";
      kind = "approval"; target = "approvals";
      const t0 = summary.match(/#(\d+)/); ticket = t0 ? Number(t0[1]) : 0;
    } else {
      for (const lb of PRICE_LABELS) {
        if (body.startsWith(lb)) { title = lb; summary = oneLine(body.slice(lb.length).replace(/^[：:\s]+/, "")); kind = "price"; target = "prices"; break; }
      }
      if (!title && /流程停在第/.test(body)) { title = "客户流程停滞提醒"; summary = oneLine(body); }
      else if (!title && /长期目标.{0,40}(没有进展|没进展)/.test(body)) { title = "长期目标停滞提醒"; summary = oneLine(body); }
      if (!title) [title, summary] = genericTitle(body);
    }
    if (agent === "Argus") { kind = "system"; target = "argus"; actionable = false; }
    return { title: cut(title || cut(body, 40), 40), summary: cut(summary, 240), body: body.slice(0, 2000),
      kind, agent, target, ticket, actionable };
  } catch {
    const s = raw.trim();
    return { title: cut(s, 40), summary: "", body: s.slice(0, 2000), kind: "system", agent: SYSTEM, target: "", ticket: 0, actionable: false };
  }
}

/** 接口条目 → 视图（后端已给结构化字段就用后端的；旧后端/脏历史=前端现算）。
 *  unreadN：旧后端只给总未读数（水位制·新在前）→ 前 N 条算未读。 */
export function toNotifyView(it: any, idx = 0, unreadN = 0): NotifyView {
  const has = it && it.title && it.kind;
  const p = has
    ? { title: cleanNotifyText(it.title), summary: cleanNotifyText(it.summary || ""), body: cleanNotifyText(it.body || it.text || ""),
        kind: (["approval", "price", "flow", "system"].includes(it.kind) ? it.kind : "system") as NotifyKind,
        agent: agentDisplay(it.agent || it.from), target: String(it.target || ""), ticket: Number(it.ticket) || 0, actionable: !!it.actionable }
    : presentNotify(it?.text, it?.from);
  return { ...p, id: Number(it?.id) || 0, ts: Number(it?.ts) || 0,
    unread: typeof it?.unread === "boolean" ? it.unread : idx < unreadN, stale: !!it?.stale };
}
