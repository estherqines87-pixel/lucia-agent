// 对话中枢「服务器替你追加的一轮」并进本机会话（英文客户批）。起因：老板批准审批单后系统自动续办，同事那一轮的回复（含
// 新报价单）原来只进了服务端对话记录与通知，原会话里看不到、刷新也没有。现在服务器把这一轮记成「待并入」（后端
// shared/chat_inbox），前端拉云同步时（挂载时 / 收到新通知时 / 窗口回到前台时）用这里的 mergeInbox 并进对应会话。新旧两
// 个对话界面（LiquidChat 2.0 / ChatHub 旧版）共用这一份。规矩：
//   · 按条目编号去重（消息上记 sid）——重复拉、多台设备各拉一次都不会出现两条；
//   · 删过的会话（本机墓碑里有）一律不并、不复活；
//   · 会话本机没有：只在条目 7 天内时新建一个会话装它（太久的不翻出来）；
//   · 只收消息里认得的字段：角色固定 ai、文字截长、附件只收带服务器引用（32 位编号）的；
// 纯函数、不 import 任何东西（node 直接跑得了·锁 test_e7_chat_inbox）。

export const INBOX_ID_RE = /^[A-Za-z0-9:_-]{1,64}$/;
const CONV_RE = /^[A-Za-z0-9]{1,32}$/;
const REF_RE = /^[0-9a-f]{32}$/;
export const NEW_CONV_MAX_AGE_MS = 7 * 86400_000;

/** 会话号的服务器写法（后端把前端会话号里非字母数字的字符去掉、截 32 位）。 */
export const convKey = (id: unknown): string => String(id ?? "").replace(/[^A-Za-z0-9]/g, "").slice(0, 32);

function cleanAtt(a: any): any | null {
  if (!a || typeof a !== "object" || !a.ref || typeof a.ref !== "object") return null;
  const id = String(a.ref.id || "");
  if (!REF_RE.test(id)) return null;
  const name = String(a.name || a.ref.name || "文件").slice(0, 255);
  const mime = String(a.mime || a.ref.mime || "").slice(0, 100);
  const size = Number(a.size ?? a.ref.size) || 0;
  const ref: any = { id, name, mime, size };
  const days = Number(a.ref.days);
  if (Number.isInteger(days) && days > 0 && days <= 3650) ref.days = days;
  return { name, mime, size, ref };
}

/** 服务器给的一条消息 → 本机消息（只留认得的字段）；不像样 → null。 */
export function cleanInboxMsg(m: any, id: string): any | null {
  if (!m || typeof m !== "object" || typeof m.text !== "string" || !m.text.trim()) return null;
  const out: any = { role: "ai", agent: typeof m.agent === "string" && /^[a-z]{1,16}$/.test(m.agent) ? m.agent : "nova",
    text: m.text.slice(0, 20000), sid: id };
  const t = Number(m.resume?.t);
  if (Number.isInteger(t) && t > 0) out.resume = { t };
  if (Array.isArray(m.atts)) {
    const atts = m.atts.map(cleanAtt).filter(Boolean).slice(0, 12);
    if (atts.length) out.atts = atts;
  }
  return out;
}

/** 把「待并入」条目并进本机会话列表；什么都没并 → 原样返回同一个数组（调用方据此不触发保存 / 推送）。 */
export function mergeInbox<C extends { id: string; msgs: any[]; updated: number }>(
  convs: C[], inbox: unknown, dels: Record<string, number> | null | undefined, now: number = Date.now(),
): C[] {
  if (!Array.isArray(inbox) || !inbox.length) return convs;
  const dead = new Set(Object.keys(dels || {}).map(convKey));
  const out = convs.slice();
  let changed = false;
  for (const it of inbox as any[]) {
    if (!it || typeof it !== "object") continue;
    const id = String(it.id || "");
    const ck = String(it.conv ?? "");                 // 服务器给的会话号本来就只有字母数字：带别的字符的一律不认（不替它「洗」成合法的）
    const ts = Number(it.ts) || 0;
    if (!INBOX_ID_RE.test(id) || !CONV_RE.test(ck) || ts <= 0) continue;
    if (dead.has(ck)) continue;                       // 删过的会话不复活
    const msg = cleanInboxMsg(it.msg, id);
    if (!msg) continue;
    const i = out.findIndex((c) => convKey(c.id) === ck);
    if (i >= 0) {
      const c = out[i];
      const msgs = Array.isArray(c.msgs) ? c.msgs : [];
      if (msgs.some((m: any) => m && m.sid === id)) continue;   // 已经并过
      out[i] = { ...c, msgs: [...msgs, msg], updated: Math.max(c.updated || 0, ts) };
    } else {
      if (now - ts > NEW_CONV_MAX_AGE_MS) continue;
      out.push({ id: ck, title: msg.text.slice(0, 24), agent: "team", msgs: [msg], updated: ts } as unknown as C);
    }
    changed = true;
  }
  if (!changed) return convs;
  return out.sort((a, b) => (b.updated || 0) - (a.updated || 0)).slice(0, 50);
}
