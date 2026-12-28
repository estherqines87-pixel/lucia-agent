// 轻量 i18n：以中文原文为 key，t("中文") 返回当前语言译文（英文缺译 → 自动回退中文，绝不崩/空）。
// 切换语言即时全局重渲染（useSyncExternalStore 订阅）。译文表在 i18n_en.ts，逐界面补全。
import { useSyncExternalStore } from "react";
import { EN as EN_BASE } from "./i18n_en";

const EN: Record<string, string> = EN_BASE;

// 马来语：核心高频词条精翻在 i18n_ms.ts，长尾缺译自动走 td 运行时翻译管道自愈（与英文同一套机制）——词典从小起步、越用越
// 全。
import { MS as MS_BASE } from "./i18n_ms";
const MS: Record<string, string> = MS_BASE;
const _DICTS: Record<string, Record<string, string>> = { en: EN, ms: MS };

// 更多界面语言——语言清单在 i18n_langs.ts（日 / 韩 / 西 / 德 / 法 / 意 / 葡 / 荷 / 波 / 泰 / 越 / 印尼），这些语言的词典
// 按需加载（选了才下载）；「部分完成」的语言缺译先显示英文，英文也没有才请 AI 临时翻译。
import { isLang, LAZY, langInfo } from "./i18n_langs";
import { urlLang } from "./i18n_langs";   // E9-4：公开演示版认 ?lang=（只在 __PUBLIC_DEMO__ 那一块里用·正常构建摇树删掉）
import { countWith } from "./plural";      // E9-5：数量 + 单位的英文单复数（tn）
export type Lang = string;

let _lang: Lang = (() => {
  if (__PUBLIC_DEMO__) {
    // 官网各语言链接进公开演示版直接是对应语言——?lang=en|ms|…（15 种里的任一·认不出忽略）。只在打开那一刻用一次：写进本机语
    // 言设置、从地址栏拿掉这一项（刷新不会又回到链接里的语言）——之后用户自己切语言仍以他选的为准。
    try {
      const q = urlLang(window.location.search);
      if (q) {
        const u = new URL(window.location.href);
        u.searchParams.delete("lang");
        window.history.replaceState(window.history.state, "", u.pathname + u.search + u.hash);
        try { localStorage.setItem("qk_lang", q); } catch { /* 隐私模式：这次照样用 */ }
        return q;
      }
    } catch { /* ignore */ }
  }
  try {
    const v = localStorage.getItem("qk_lang");
    return isLang(v) ? v : "zh";
  } catch { return "zh"; }
})();

const _subs = new Set<() => void>();

// 当前界面语言写到 <html data-qk-lang>，样式表里「英 / 马等外文比中文长」的排版放宽（如卡头说明可以折行）只认中文以外才
// 生效——中文界面样式与原来一样。不改 <html lang>（它影响缺字时的字形选择）。
function _markLang(): void {
  try { document.documentElement.setAttribute("data-qk-lang", _lang); } catch { /* 非浏览器环境 */ }
}
_markLang();

export function getLang(): Lang { return _lang; }
export function setLang(l: Lang): void {
  _lang = isLang(l) ? l : "zh";
  try { localStorage.setItem("qk_lang", _lang); } catch { /* ignore */ }
  _markLang();
  if (!_DICTS[_lang] && LAZY[_lang]) void loadLang(_lang);   // 按需加载的语言：词典到了再重渲染一次
  _subs.forEach((f) => f());
}

/** 按需加载一门语言的词典（已加载 / 不认识的语言 → 直接返回）。加载失败 → 照旧显示英文兜底，不报错。 */
export async function loadLang(code: string): Promise<boolean> {
  if (_DICTS[code]) return true;
  const ld = LAZY[code];
  if (!ld) return false;
  try {
    const m = await ld();
    _DICTS[code] = m.default || {};
    delete _patCache[code];
    _patHit.clear();
    _subs.forEach((f) => f());
    return true;
  } catch { return false; }
}

/** 「部分完成」的语言缺译时用英文兜底（英 / 马 / 中文不兜底·行为与原来一样）。 */
function _fb(): Record<string, string> | undefined {
  return _lang !== "en" && langInfo(_lang)?.status === "partial" ? _DICTS.en : undefined;
}

/** 翻译：中文原文 → 当前语言。缺译 → 自动走运行时翻译管道（td 同一套批量+缓存），
 *  译好即全局重渲染——不需要每版手补词典；未译到之前暂显中文（fail-open 绝不空/崩）。 */
export function t(zh: string): string {
  if (_lang === "zh") return zh;
  return _DICTS[_lang]?.[zh] ?? _fb()?.[zh] ?? td(zh);
}

/** 同一个中文词在不同地方要不同译法时用：如数量单位「家」——客户数里是 customers、别处是 companies。中文界面原样返回 zh（
 *  与 t(zh) 一字不差）；其它语言先查「zh｜用途」这条词典，没有再按 t(zh)。 */
export function tc(zh: string, ctx: string): string {
  if (_lang === "zh") return zh;
  const k = `${zh}｜${ctx}`;
  return _DICTS[_lang]?.[k] ?? _fb()?.[k] ?? t(zh);
}

/** 「数量 + 单位」（英文界面原来「1 items」「1 records」）：中文 = `${n} ${zh}`（与原来 `${n} ${t(zh)}` 一字不差）；英文
 *  按数量取单复数——1 用单数（词典里的复数自动变单数·多个词的译法不动）、其余照词典的复数，单位前后多余空格去掉；马来语
 *  与其它语言 = `${n} ${t(zh)}`（不变）。ctx 同 tc（同一个字不同用途不同译法）。规则在 plural.ts（纯函数）。 */
export function tn(n: unknown, zh: string, ctx?: string): string {
  return countWith(n, ctx ? tc(zh, ctx) : t(zh), _lang);
}

/** 演示数据整份跟界面语言（公开演示版 / 没有后端地址时的演示态）：对象 / 数组里每个字符串值逐个只查词典（tKnown·不送 AI—
 *  —公开演示版没有后端），键名不动；中文界面原样返回同一个对象（一字不差）。**只给演示数据用**——真实数据一律不许经过这
 *  里（真实数据按原样显示 / 照旧走 td）。 */
export function tDemo<T>(x: T): T {
  if (_lang === "zh") return x;
  const walk = (v: unknown): unknown => typeof v === "string" ? tKnown(v)
    : Array.isArray(v) ? v.map(walk)
    : v && typeof v === "object" && Object.getPrototypeOf(v) === Object.prototype
      ? Object.fromEntries(Object.entries(v as Record<string, unknown>).map(([k, w]) => [k, walk(w)])) : v;
  return walk(x) as T;
}

/** 精确命中才译：词典有该整串 → 译文；否则原样返回（不排队、不送管道）。
 *  用于 AI 回复/面板正文这类长文里的「已知固定话术」（如降级提示），零成本零副作用。 */
export function tKnown(s: string): string {
  if (_lang === "zh" || !s) return s;
  return _DICTS[_lang]?.[s] ?? _fb()?.[s] ?? s;
}

/** 组件订阅语言变化（切换时自动重渲染）。在每个含文案的组件顶部调用一次。 */
export function useLang(): Lang {
  return useSyncExternalStore(
    (cb) => { _subs.add(cb); return () => { _subs.delete(cb); }; },
    getLang, getLang,
  );
}

// ── 后端数据值实时翻译──
// td(value)：英文模式下，固定表(EN)有→直接译；表无且含中文→调翻译接口(批量+缓存)，译好后通知重渲染。
// 翻译接口由 api 注入(避免 i18n↔api 循环依赖)。fail-open：未译/失败暂显原文。
let _translateFn: ((texts: string[], to: string) => Promise<Record<string, string>>) | null = null;
export function setTranslateFn(fn: (texts: string[], to: string) => Promise<Record<string, string>>): void { _translateFn = fn; }

// 译缓存键带语言前缀（`en:原文` / `ms:原文`）——三语后同一原文在不同语言各有译文。
const _td = new Map<string, string>();
try {
  const s = localStorage.getItem("qk_td_cache");
  if (s) { const o = JSON.parse(s); for (const k in o) _td.set(k, o[k]); }
  // 兼容迁移：旧版英文缓存（qk_td_en·无前缀）搬进新键，避免升级后英文界面闪中文重译一遍
  const legacy = localStorage.getItem("qk_td_en");
  if (legacy) {
    const o = JSON.parse(legacy);
    for (const k in o) if (!_td.has("en:" + k)) _td.set("en:" + k, o[k]);
    localStorage.removeItem("qk_td_en");
  }
} catch { /* ignore */ }
const _pending = new Set<string>();
const _failed = new Set<string>();   // 本次会话已请求但没译出来的串：不再反复请求（防 401/断网请求风暴）
let _flushT = 0;
let _retryT = 0;
const _CJK = /[一-鿿]/;
// 「数字+中文单位」组合串的即时英译（后端计数文案如「331 个产品」，等异步翻译会闪中文）
const _UNITS: Array<[RegExp, string]> = [
  [/^(\d+) ?个产品$/, "$1 products"], [/^(\d+) ?名在职$/, "$1 active staff"], [/^(\d+) ?片$/, "$1 chunks"],
  [/^(\d+) ?项$/, "$1 items"], [/^(\d+) ?篇$/, "$1 docs"], [/^(\d+) ?段$/, "$1 segments"],
  [/^(\d+) ?条$/, "$1 entries"], [/^(\d+) ?张$/, "$1 tables"], [/^(\d+) ?人$/, "$1 members"],
  [/^(\d+) ?家$/, "$1 accounts"], [/^(\d+) ?单$/, "$1 orders"], [/^(\d+) ?份资料$/, "$1 files"],
  [/^(\d+) ?个已启用$/, "$1 enabled"], [/^(\d+) ?分$/, "$1 pts"], [/^(\d+) ?名$/, "$1 people"],
  [/^(\d+) ?件$/, "$1 cases"], [/^(\d+) ?次$/, "$1 runs"], [/^(.{1,24}?) ?服务$/, "$1 · service"],
];
const _ROLES: Record<string, string> = { "中控": "Orchestrator", "销售": "Sales", "客户": "Clients", "经营": "Operations", "客服": "Support", "秘书": "Secretary", "经理": "Manager", "运营": "Ops", "只读": "Read-only", "老板": "Boss" };
function _roleFix(s: string): string {
  const seg = s.split(" · ").map((p) => _ROLES[p] || p).join(" · ");
  return seg.replace(/·(中控|销售|客户|经营|客服|秘书)/g, (_, r) => "·" + _ROLES[r]);
}
function _unitEn(s: string): string | null {
  for (const [re, rep] of _UNITS) { if (re.test(s)) return s.replace(re, rep); }
  return null;
}
// ── 带占位的句型──
// 词典键可以写成「审批单 #{n} 待您批复」，译文同样带 {n}（已有用法：「整理了 {n} 段对话」）。
// 整串没命中时，t()/td() 先按这些句型再匹配一次——数字、名字原样代入，不再送 AI 临时翻译
// （AI 不可用时，原来这类带数字/名字的句子全部停在中文）。占位名 n/d=只匹配数字，其它名字=任意文本（最短匹配）。
type _Pat = { re: RegExp; names: string[]; key: string; score: number };
const _patCache: Record<string, _Pat[]> = {};
const _patHit = new Map<string, string | null>();
function _pats(lang: string): _Pat[] {
  if (_patCache[lang]) return _patCache[lang];
  const out: _Pat[] = [];
  for (const key of Object.keys(_DICTS[lang] || {})) {
    if (!key.includes("{")) continue;
    const names: string[] = [];
    const src = key.split(/(\{\w+\})/).map((p) => {
      const m = p.match(/^\{(\w+)\}$/);
      if (!m) return p.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
      names.push(m[1]);
      return m[1] === "n" || m[1] === "d" ? "(\\d[\\d,.]*)" : "(.+?)";
    }).join("");
    if (names.length) out.push({ re: new RegExp(`^${src}$`), names, key, score: key.replace(/\{\w+\}/g, "").length });
  }
  out.sort((a, b) => b.score - a.score);   // 固定字越多越具体，先试
  return (_patCache[lang] = out);
}
function _byPattern(s: string, lg: string = _lang): string | null {
  const ck = lg + ":" + s;
  const hit = _patHit.get(ck); if (hit !== undefined) return hit;
  let r: string | null = null;
  for (const p of _pats(lg)) {
    const m = s.match(p.re); if (!m) continue;
    // 代入的文字若本身是词典里的词/句型（流程名、步骤名、价格档位…）一并译掉；
    // 词典里没有的（客户名、人名、产品名）单独排队送翻译管道——AI 可用时译好重渲染，不可用时原样显示
    let wait = false;
    r = _DICTS[lg][p.key].replace(/\{(\w+)\}/g, (x, k) => {
      const i = p.names.indexOf(k); if (i < 0) return x;
      const v = _quiet(m[i + 1]);
      if (!_CJK.test(v)) return v;
      const vl = _quietList(m[i + 1]); if (vl !== null) return vl;   // 「A > B」「A、B」「来源 11-16」：每段都认识就逐段译
      const v2 = td(v); if (_CJK.test(v2)) wait = true; return v2;
    });
    if (wait) return r;   // 还有片段在等翻译：不进缓存，译好后重渲染时重新代入
    break;
  }
  if (_patHit.size > 5000) _patHit.clear();
  _patHit.set(ck, r);
  return r;
}

// 只查词典与句型、绝不排队送 AI（给句型里代入的片段用）
function _quiet(v: string): string {
  if (!v || !_CJK.test(v)) return v;
  const d = _DICTS[_lang]?.[v]; if (d) return d;
  const p = v.length <= 400 ? _byPattern(v) : null;
  return p ?? v;
}

// 后端拼出来的片段常是「几样东西接起来的」：依据顺序「A > B > C」、并列「A、B」、两句「A；B」、「来源 11-16」（来源 +
// 日期）、「「签约」」（带引号的步骤名）。每一段都在词典 / 句型里才逐段译；有一段不认识 → null，调用方照原来整段处理（
// 送翻译管道 / 原样）——所以客户名、人名不会被拆开乱译。
const _LIST_SEPS: Array<[string, string]> = [[" > ", " > "], ["；", "; "], ["、", ", "]];
function _quietList(v: string, depth = 0): string | null {
  if (!v || depth > 3) return null;
  const one = (p: string): string | null => {
    const q = _quiet(p); if (!_CJK.test(q)) return q;
    return _quietList(p, depth + 1);
  };
  const qm = v.match(/^「([^「」]+)」$/);
  if (qm) { const h = one(qm[1]); return h === null ? null : `"${h}"`; }
  const dm = v.match(/^(.*\S) (\d{4}-\d{2}-\d{2}|\d{2}-\d{2})$/);
  if (dm) { const h = one(dm[1]); return h === null ? null : `${h} ${dm[2]}`; }
  for (const [sep, out] of _LIST_SEPS) {
    if (!v.includes(sep)) continue;
    const parts = v.split(sep).map(one);
    if (parts.every((x) => x !== null)) return parts.join(out);
  }
  return null;
}

/** 冒号：中文界面用全角「：」，其它语言用半角加空格（原来模板里写死「：」，英文界面出现「Customer code：C0123」）。 */
export function colon(): string { return _lang === "zh" ? "：" : ": "; }

/** 拼起来的长文（通知摘要/正文：多行、「原因 · 内容」）：整串词典/句型没命中时，按行、再按「 · 」分段各自翻。 */
export function tdSeg(v: any): string {
  const s = v == null ? "" : String(v);
  if (_lang === "zh" || !s || !_CJK.test(s)) return s;
  if (_DICTS[_lang]?.[s]) return _DICTS[_lang][s];
  if (s.includes("\n")) return s.split("\n").map((ln) => tdSeg(ln)).join("\n");
  if (s.includes(" · ") && s.length <= 400 && _byPattern(s) === null) return s.split(" · ").map((p) => td(p)).join(" · ");
  return td(s);
}

/** 语言切换时回调（非组件场景用，如浏览器标签页标题）；返回取消订阅。 */
export function onLang(fn: () => void): () => void { _subs.add(fn); return () => { _subs.delete(fn); }; }

/** 带变量的句子：tf("审批单 #{n} 待您批复", { n: 39 })。词典有该句型 → 译文代入变量；没有 → 中文句型代入变量。 */
export function tf(zh: string, vars: Record<string, string | number>): string {
  const pat = _lang === "zh" ? zh : (_DICTS[_lang]?.[zh] ?? _fb()?.[zh] ?? zh);
  return pat.replace(/\{(\w+)\}/g, (x, k) => (k in vars ? String(vars[k]) : x));
}

function _persistTd() { try { localStorage.setItem("qk_td_cache", JSON.stringify(Object.fromEntries(_td))); } catch { /* ignore */ } }

/** 翻译数据值：UI 固定文案用 t()，后端/动态数据值用 td()。中文模式或非中文 → 原样。 */
export function td(v: any): string {
  const s = v == null ? "" : String(v);
  if (_lang === "zh" || !s) return s;
  const tbl = _DICTS[_lang]?.[s] ?? _fb()?.[s]; if (tbl) return tbl;   // 固定表优先（UI / 已知演示值·部分完成的语言用英文兜底）
  if (!_CJK.test(s)) return s;                       // 非中文 → 原样
  if (s.length > 120) return (s.length <= 400 && _byPattern(s)) || s;   // 超长：只认词典与句型（不送 AI）
  if (_lang === "en") {                               // 角色/单位即时转换是英文专属捷径（马来语走管道）
    const rf = _roleFix(s); if (!_CJK.test(rf)) return rf;
    const u = _unitEn(rf); if (u !== null) return u;
  }
  const pt = _byPattern(s); if (pt !== null) return pt;   // 带占位的句型（数字/名字原样代入）
  if (_fb()) { const pe = _byPattern(s, "en"); if (pe !== null) return pe; }   // 部分完成的语言：英文句型兜底
  const ql = _quietList(s); if (ql !== null) return ql;   // 「A；B」「A、B」这类接起来的，每段都认识就逐段译（不送 AI）
  const key = _lang + ":" + s;                        // 缓存/队列键带语言前缀（各语言独立译文）
  const c = _td.get(key); if (c) return c;            // 译缓存命中（零延迟）
  if (!_pending.has(key) && !_failed.has(key)) { _pending.add(key); if (!_flushT) _flushT = window.setTimeout(_doFlush, 250); }
  return s;                                          // 未译 → 暂显原文，译完重渲染
}

async function _doFlush(): Promise<void> {
  _flushT = 0;
  const all = [..._pending]; _pending.clear();
  if (!all.length || !_translateFn) return;
  let any = false;
  // 队列键=「语言:原文」→ 先按语言分组，各组分别请求（en/ms 各要各的译文）
  const byLang = new Map<string, string[]>();
  for (const k of all) {
    const i = k.indexOf(":");
    const lang = k.slice(0, i);
    (byLang.get(lang) || byLang.set(lang, []).get(lang)!).push(k.slice(i + 1));
  }
  // 普查#17：后端单次只译前 80 条——原来整包一次发，第 81 条起没回来却被记进 _failed
  // （「没译」被当成「译失败」，本会话永久显示中文）。按 80 分批发，条条都真被译过。
  for (const [lang, texts] of byLang) {
    for (let i = 0; i < texts.length; i += 80) {
      const batch = texts.slice(i, i + 80);
      try {
        const r = await _translateFn(batch, lang);
        for (const s of batch) {
          const v = (r || {})[s];
          if (v && v !== s) { _td.set(lang + ":" + s, v); any = true; }
          else _failed.add(lang + ":" + s);   // 真译过没译出来→本会话不再重试
        }
      } catch { batch.forEach((s) => _failed.add(lang + ":" + s)); /* fail-open：失败保持原文 */ }
    }
  }
  if (any) { _persistTd(); _subs.forEach((f) => f()); }   // 译完通知所有 useLang 订阅者重渲染
  // 自愈重试：本轮有「没译出来」的（如后端 LLM 暂不可用），2 分钟后放行重试一轮。
  // 单定时器 + 每 2 分钟最多 1 次请求，不会风暴；服务恢复后无需刷新页面自动补翻。
  if (_failed.size && !_retryT) {
    _retryT = window.setTimeout(() => {
      _retryT = 0;
      const back = [..._failed]; _failed.clear();
      back.forEach((k) => _pending.add(k));
      if (!_flushT) _flushT = window.setTimeout(_doFlush, 250);
    }, 120_000);
  }
}

/** 登录成功后调用：清掉「失败重试黑名单」，让此前没译上的串再试一次（登录前 401 拦下的场景）。 */
export function retryTranslations(): void { _failed.clear(); _subs.forEach((f) => f()); }

// 启动时上次选的是按需加载的语言 → 立即去取词典（取到前先显示英文兜底）
if (!_DICTS[_lang] && LAZY[_lang]) void loadLang(_lang);
