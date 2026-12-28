// 对话保存（本机历史 + 云同步）时，附件与「用了 N 步」怎么留。新旧两个对话界面（LiquidChat 2.0 / ChatHub 旧版）共用这一
// 份——原来两边各写一遍，保存时把附件和步骤整个剥掉，重开对话只剩文字。
// 规矩：
//   · 附件只剥 base64（文件内容·大图会撑爆本机存储与 1.6MB 云同步上限），留引用 ref={id, name, mime, size}——
//     后端在转给浏览器之前已把同事生成的文件加密存了一份（shared/upload_vault·默认 90 天·只本人能取），重开对话按引用取回；
//     没有引用的附件（服务器没存下来：没钥匙 / 太大 / 旧后端）照旧不进历史（与原来一样）。
//   · 步骤原样保留（每步就几个短字段·最多 60 步）。
//   · 云同步 1.6MB 上限的逐级瘦身只砍长文字 / 会话条数 / 每会话条数，不单独把引用或步骤丢掉。
// 纯函数、不 import 任何东西（node 直接跑得了·锁 test_output_files_keep_1108）。

export const OUT_ID_RE = /^[0-9a-f]{32}$/;
export type AttRef = { id: string; name: string; mime: string; size: number; days?: number };   // days：服务器这台留几天（旧后端没有）
export type LiteAtt = { name: string; mime: string; size: number; ref: AttRef };

/** 附件带的服务器引用编号（没有 / 形状不对 → 空串）。 */
export function refIdOf(a: any): string {
  const id = a && typeof a === "object" && a.ref && typeof a.ref === "object" ? String(a.ref.id || "") : "";
  return OUT_ID_RE.test(id) ? id : "";
}

/** 一个附件 → 能存进历史的样子：只留引用与文件名 / 类型 / 大小，不留文件内容。没有引用 → null。 */
export function liteAtt(a: any): LiteAtt | null {
  const id = refIdOf(a);
  if (!id) return null;
  const r = a.ref;
  const ref: AttRef = {
    id,
    name: String(r.name || a.name || "文件").slice(0, 255),
    mime: String(r.mime || a.mime || "").slice(0, 100),
    size: Number(r.size ?? a.size) || 0,
  };
  const days = Number(r.days);
  if (Number.isInteger(days) && days > 0 && days <= 3650) ref.days = days;
  return { name: ref.name, mime: ref.mime, size: ref.size, ref };
}

/** 一条消息 → 能存进历史的样子：附件只留引用（一个都没有就不带 atts），步骤原样保留。 */
export function liteMsg<M>(m: M): M {
  const x: any = m;
  if (!x || typeof x !== "object" || x.atts === undefined) return m;
  const kept = Array.isArray(x.atts) ? x.atts.map(liteAtt).filter(Boolean) : [];
  return { ...x, atts: kept.length ? kept : undefined };
}

/** 本机历史与云同步共用：最多 50 个会话，每条消息过一遍 liteMsg。 */
export function liteConvs<C extends { msgs?: any[] }>(cs: C[]): C[] {
  return cs.slice(0, 50).map((c) => ({ ...c, msgs: (c.msgs || []).map(liteMsg) }));
}

// 推送体积闸：按 **UTF-8 字节**对齐后端 2MB 上限(length 是 UTF-16 单位,中文每字 3 字节——按 length 判会"前端觉得不超、后
// 端拒收"→云同步静默永久失效)。逐级瘦身+硬保证。
export const utf8Bytes = (s: string): number => { try { return new Blob([s]).size; } catch { return s.length * 3; } };
export const SYNC_BYTE_CAP = 1_600_000;

export function fitSyncPayload(cs: Array<{ msgs?: any[] }>, dels: Record<string, number>): string {
  let convs: any[] = liteConvs(cs);
  let s = JSON.stringify({ v: 2, convs, dels });
  if (utf8Bytes(s) > SYNC_BYTE_CAP) {
    convs = convs.map((c) => ({ ...c, msgs: c.msgs.map((m: any) => (typeof m.text === "string" && m.text.length > 4000 ? { ...m, text: m.text.slice(0, 4000) + "…" } : m)) }));
    s = JSON.stringify({ v: 2, convs, dels });
  }
  for (const cap of [30, 15, 8]) {
    if (utf8Bytes(s) <= SYNC_BYTE_CAP) break;
    convs = convs.slice(0, cap);
    s = JSON.stringify({ v: 2, convs, dels });
  }
  // 硬保证：仍超限(单会话消息巨多)→逐会话砍到最近 30 条,再不行逐个丢最旧会话
  while (utf8Bytes(s) > SYNC_BYTE_CAP && convs.some((c) => c.msgs.length > 30)) {
    convs = convs.map((c) => ({ ...c, msgs: c.msgs.slice(-30) }));
    s = JSON.stringify({ v: 2, convs, dels });
  }
  while (utf8Bytes(s) > SYNC_BYTE_CAP && convs.length > 1) {
    convs = convs.slice(0, convs.length - 1);
    s = JSON.stringify({ v: 2, convs, dels });
  }
  return s;
}
