// 英文单复数（英文界面原来「1 items」「1 records」）——纯函数、不依赖任何模块（node 直接跑测试）。调用方用 i18n.ts 的
// tn(n, "项")：中文 = `${n} ${zh}`（与原来 `${n} ${t(zh)}` 一字不差），英文 1 用单数、其余复数，马来语与其它语言不变。

/** 英文复数 → 单数（只认一个英文词：people→person、-ies→-y、-xes/-ches/-shes→去 es、-s→去 s；-ss / -us / -is 结尾不动；多个词的译法原样）。 */
export function singularEn(w: string): string {
  if (!/^[A-Za-z]+$/.test(w)) return w;
  if (/^people$/i.test(w)) return w[0] === "P" ? "Person" : "person";
  if (/(ss|us|is)$/i.test(w)) return w;
  if (/[^aeiou]ies$/i.test(w)) return w.slice(0, -3) + "y";
  if (/(x|ch|sh)es$/i.test(w)) return w.slice(0, -2);
  if (/s$/i.test(w)) return w.slice(0, -1);
  return w;
}

/** 「数量 + 单位」：英文按数量取单复数（单位前后多余空格去掉·「1,000」这类千分位照认）；其它语言 = `${n} ${unit}` 原样。 */
export function countWith(n: unknown, unit: string, lang: string): string {
  if (lang !== "en") return `${n} ${unit}`;
  const w = unit.trim();
  return `${n} ${Number(String(n).replace(/,/g, "")) === 1 ? singularEn(w) : w}`;
}
