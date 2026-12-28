// 社区版（开源）还是商业版：只看后端 /api/version 有没有 edition="community"（商业版后端不带这个键）。
// 社区版没有服务方 → 充值 / 兑换 / 开票 / 联系服务方 / 工单 / 意见反馈这几处入口收起。没连后端 / 旧后端 = 商业版（与原来一样）。
import { useSyncExternalStore } from "react";
import { api, hasBackend } from "./api";

let _on = false;
let _setup = false;   // 刚装好、一家企业都还没注册
let _asked = false;
const _subs = new Set<() => void>();

function _ask(): void {
  if (__PUBLIC_DEMO__) { return; }   // 公开演示版不发任何后端请求
  if (_asked || !hasBackend()) return;
  _asked = true;
  api.clientVersion()
    .then((r: any) => { if (r?.edition === "community" && !_on) { _on = true; _setup = !!r.setup_needed; _subs.forEach((f) => f()); } })
    .catch(() => { _asked = false; });   // 没连上：下一个用到它的界面再问一次
}

function _subscribe(f: () => void): () => void {
  _subs.add(f);
  _ask();
  return () => { _subs.delete(f); };
}

export function useCommunity(): boolean {
  return useSyncExternalStore(_subscribe, () => _on);
}

/** 社区版刚装好、还没有任何企业：注册页要停在「创建企业」（默认的「凭邀请码加入」此时谁也没有邀请码）。 */
export function useSetupNeeded(): boolean {
  return useSyncExternalStore(_subscribe, () => _setup);
}
