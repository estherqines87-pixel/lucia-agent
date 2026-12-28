// 界面金额格式化（英文客户实测：马来西亚企业的经营概览 / 营收图 / 待批单 / 团队动态金额一律显示「¥」）。全站金额符号只
// 从这里取：企业本币由后端 /api/auth/me 的 currency 告诉前端（api.ts 读 /me 时顺手交给 setCurrency）；读不到 / 旧后端没
// 这个字段 / 没登录 = 人民币 = 与改前逐字节一样。改币种只换符号与写法，**绝不换算金额**（数据按什么币种录入就是什么）。
// 积分不是货币，不走这里。紧凑写法跟界面语言：中文「万」，其它语言 K / M（沿用原来英文界面的换算规矩）。公开演示版（官
// 网 demo）：英 / 马等非中文界面用 RM 显示演示数据金额（演示数据数值不改），中文界面仍是 ¥。
import { useSyncExternalStore } from "react";
import { getLang, onLang } from "./i18n";

// 代码 → [符号, 价格小数位, 中文名]。顺序 = 设置页下拉框顺序；与后端 shared/ent_currency.CURRENCIES 同一组代码（锁 test_e4_currency）。
export const CURRENCIES: Record<string, [string, number, string]> = {
  CNY: ["¥", 2, "人民币"],
  MYR: ["RM", 2, "马来西亚令吉"],
  SGD: ["S$", 2, "新加坡元"],
  USD: ["$", 2, "美元"],
  EUR: ["€", 2, "欧元"],
  GBP: ["£", 2, "英镑"],
  AUD: ["A$", 2, "澳元"],
  HKD: ["HK$", 2, "港币"],
  TWD: ["NT$", 2, "新台币"],
  THB: ["฿", 2, "泰铢"],
  IDR: ["Rp", 0, "印尼盾"],
  VND: ["₫", 0, "越南盾"],
  PHP: ["₱", 2, "菲律宾比索"],
  JPY: ["JP¥", 0, "日元"],
  KRW: ["₩", 0, "韩元"],
};
const DEFAULT = "CNY";

let _cur = DEFAULT;
let _loaded = false;     // 这次登录读到过 /api/auth/me 没有（读到了才不再去读）
let _loading = false;
let _loader: (() => Promise<unknown> | null) | null = null;
const _subs = new Set<() => void>();
const _notify = () => { _subs.forEach((f) => { try { f(); } catch { /* 忽略 */ } }); };

function _valid(code: unknown): string {
  const c = String(code ?? "").trim().toUpperCase();
  const c2 = c === "RMB" ? "CNY" : c;
  return Object.prototype.hasOwnProperty.call(CURRENCIES, c2) ? c2 : "";
}

/** 此刻界面金额用的本币代码。 */
export function currencyCode(): string {
  if (__PUBLIC_DEMO__) { return getLang() === "zh" ? "CNY" : "MYR"; }
  return _cur;
}

/** 收到服务端说的本币（/api/auth/me 的 currency·设置页改完回的 currency）。认不出 / 没有 = 人民币。 */
export function setCurrency(code: unknown): void {
  const c = _valid(code) || DEFAULT;
  _loaded = true;
  if (c === _cur) return;
  _cur = c;
  _notify();
}

/** 换账号 / 退出登录：回到人民币，下次用到时重新读。 */
export function resetCurrency(): void {
  _loaded = false;
  _loading = false;
  if (_cur === DEFAULT) return;
  _cur = DEFAULT;
  _notify();
}

/** api.ts 登记「怎么读本币」（读 /api/auth/me·没登录返回 null）——避免 money ↔ api 互相 import。 */
export function setCurrencyLoader(fn: (() => Promise<unknown> | null) | null): void { _loader = fn; }

function _ensure(): void {
  if (_loaded || _loading || !_loader) return;
  let p: Promise<unknown> | null = null;
  try { p = _loader(); } catch { p = null; }
  if (!p) return;
  _loading = true;
  p.catch(() => { /* 读不到 = 照旧人民币，下次再读 */ }).finally(() => { _loading = false; });
}

/** 组件订阅本币（读到 / 老板改了 → 重渲染）；顺带触发一次读取。公开演示版跟着界面语言变，所以也订阅语言。 */
export function useCurrency(): string {
  return useSyncExternalStore(
    (cb) => {
      _subs.add(cb);
      const off = onLang(cb);
      _ensure();
      return () => { _subs.delete(cb); off(); };
    },
    currencyCode, currencyCode,
  );
}

/** 本币符号（「¥」「RM」「S$」…）。 */
export function moneySym(): string { return CURRENCIES[currencyCode()]?.[0] ?? "¥"; }

/** 额度项等写死「¥」当单位标记的地方：显示时换成本币符号；别的单位（%）原样。 */
export function unitLabel(u: string): string { return u === "¥" ? moneySym() : u; }

/** 金额：后端给的原始数（如 5820000）→「¥582万」/「¥5.8M」；缺失 / 不是数 → 「—」。
 *  compact=false → 不缩写（「¥5,820,000」·四舍五入到整数）。 */
export function fmtMoney(n: unknown, opts?: { compact?: boolean }): string {
  const v = Number(n);
  if (n == null || isNaN(v)) return "—";
  const s = moneySym();
  if (opts?.compact === false) return `${s}${Math.round(v).toLocaleString()}`;
  if (getLang() !== "zh") {                       // 英文 / 马来语等：万 → K / M（¥1.2万→¥12K、¥745万→¥7.5M）
    if (v >= 1e6) return `${s}${(v / 1e6).toFixed(1)}M`;
    if (v >= 1e3) return `${s}${(v / 1e3).toFixed(v >= 1e4 ? 0 : 1)}K`;
    return `${s}${Math.round(v).toLocaleString()}`;
  }
  if (v >= 10000) { const w = v / 10000; return `${s}${Number.isInteger(w) ? w : w.toFixed(1)}万`; }
  return `${s}${Math.round(v).toLocaleString()}`;
}

/** 单价（价格管理）：两位小数（日元 / 韩元 / 越南盾 / 印尼盾没有小数）；缺失 / 不是数 → 「—」。 */
export function fmtPrice(v: unknown): string {
  const n = Number(v);
  if (v == null || v === "" || isNaN(n)) return "—";
  const dp = CURRENCIES[currencyCode()]?.[1] ?? 2;
  return `${moneySym()}${n.toLocaleString(undefined, { minimumFractionDigits: dp, maximumFractionDigits: dp })}`;
}

/** 界面里写死、带人民币字样的固定文字（演示数据「¥15,328」、标题单位「万元」、提示句里的「¥{x}」）：**先翻译好再交给它**。
 *  人民币原样返回（逐字节不变）；别的币种把「¥」换成本币符号、「万元」换成「万 + 符号」。只给界面固定文字用，后端发来的文字别过它。 */
export function curText(s: string): string {
  const c = currencyCode();
  if (c === DEFAULT || !s) return s;
  const sym = moneySym();
  return s.replace(/万元/g, `万${sym}`).split("¥").join(sym);
}

// 用户在金额输入框里顺手带上的符号 / 币种代码 / 千分位逗号 / 空格（原来各处只剥「¥」，马币企业填「RM5000」会认不出）
const _SYM_RE = /US\$|S\$|A\$|HK\$|NT\$|JP¥|RM|Rp|[¥￥$€£￡฿₫₱₩]|\b(?:CNY|RMB|MYR|SGD|USD|EUR|GBP|AUD|HKD|TWD|THB|IDR|VND|PHP|JPY|KRW)\b/gi;
/** 金额输入框的原文 → 只剩数字与小数点等（不剥「%」——调用方按需自己剥）。 */
export function stripMoney(s: unknown): string {
  return String(s ?? "").replace(_SYM_RE, "").replace(/[,\s]/g, "");
}
