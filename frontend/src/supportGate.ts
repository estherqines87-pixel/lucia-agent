// 「帮助与工单」是否已被老板关掉（接上服务端只读信号 me.support）。不 import 任何东西。老板：侧栏直接看功能开关
// FF_SUPPORT（/api/dashboard/flags 只给老板）；员工 / 经理拿不到开关表——工单页一打开收到 403（功能已关闭）就在这里记一
// 笔，侧栏随即把入口收起（本次打开期间有效；老板重新打开后刷新页面即恢复）。
let _off = false;
const _subs = new Set<() => void>();

export function markSupportOff(): void {
  if (_off) return;
  _off = true;
  _subs.forEach((f) => { try { f(); } catch { /* 忽略 */ } });
}

export function supportOffSeen(): boolean { return _off; }

export function subscribeSupportOff(f: () => void): () => void {
  _subs.add(f);
  return () => { _subs.delete(f); };
}

/** 侧栏要不要收起「帮助与工单」：服务端 /api/auth/me 的只读信号 support 明确是 false 就收（所有人）；老板另按开关（明确
 *  是 false 才收）；其他人按工单页收到过「已关闭」。读不到（旧后端没这个字段）= 不收，照原来的规则。 */
export function supportHidden(role: string, flags: Record<string, unknown> | null | undefined, seenOff: boolean,
  serverOn?: unknown): boolean {
  if (serverOn === false) return true;
  if (role === "boss" && flags && flags.FF_SUPPORT === false) return true;
  return seenOff;
}
