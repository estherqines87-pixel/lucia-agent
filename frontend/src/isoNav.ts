// 从别的页面直达「隔离与演练」的某个页签（渠道还在试运行时，系统页渠道行与接入成功页要能一步跳到「隔离与演练 › 渠道试运
// 行」）。不 import 任何东西（node 能直接跑测试）；只有 2.0 外壳注册了跳页函数才会出跳转按钮——老版外壳 / 没有这一页权限
// 的人 canGoIsolation()=false → 只显示文字提示，不出点了没反应的按钮。
export const ISO_PAGE = "隔离与演练";

let _want: string | null = null;
let _nav: ((page: string) => void) | null = null;

/** 2.0 外壳登记跳页函数（只给能进「隔离与演练」的人登记）。返回撤销函数。 */
export function registerPageNav(fn: (page: string) => void): () => void {
  _nav = fn;
  return () => { if (_nav === fn) _nav = null; };
}

export function canGoIsolation(): boolean { return _nav !== null; }

/** 跳到「隔离与演练」并选中 tab 这个页签。没登记跳页函数 → 什么都不做、返回 false。 */
export function goIsolationTab(tab: string): boolean {
  if (!_nav) return false;
  _want = tab;
  try {
    if (typeof window !== "undefined") window.dispatchEvent(new CustomEvent("qk-iso-tab", { detail: tab }));
  } catch { /* 老浏览器没有 CustomEvent：页面挂载时照样从 takeIsolationTab 取 */ }
  _nav(ISO_PAGE);
  return true;
}

/** 「隔离与演练」页挂载时取一次想要的页签（取完就清掉，下次正常打开回到第一个页签）。 */
export function takeIsolationTab(): string | null {
  const w = _want;
  _want = null;
  return w;
}
