// 界面语言注册表。加一门语言＝三步：① 在下面 LANGS 登记一行（代码 / 本语言名字 / 完成度 / 人名公司名怎么写）；② 在 LAZY
// 里登记按需加载；
// ③ 在 locales/ 放一份词典（键＝中文原文，与 i18n_en.ts 同一套键）。完成度：
//   base＝中文原文本身；full＝界面词条全部译完（英 / 马·随包加载·test_i18n_coverage_1013 锁每个界面串都有）；
//   partial＝只译了一部分——至少把 locales/core_keys.ts 的核心词条译全（test_b7_i18n_langs 锁），没译的先显示英文，英文也没有才请 AI 临时翻译。
// 人名 / 公司名：拉丁字母语言一律写拼音（与英文态同一规矩）；日语保留汉字原文；韩语、泰语等非拉丁文字写拼音（拉丁字母）——
// 运行时 AI 翻译按这里的 names 下指令（后端 shared/auto_translate 同一张表）。
export type LangInfo = {
  code: string;
  native: string;                       // 语言选择器里显示的名字（用这门语言自己写）
  status: "base" | "full" | "partial";
  names: "original" | "pinyin";         // 人名 / 公司名：保留中文原文 / 写拼音
};

export const LANGS: LangInfo[] = [
  { code: "zh", native: "简体中文", status: "base", names: "original" },
  { code: "en", native: "English", status: "full", names: "pinyin" },
  { code: "ms", native: "Bahasa Melayu", status: "full", names: "pinyin" },
  { code: "ja", native: "日本語", status: "partial", names: "original" },
  { code: "ko", native: "한국어", status: "partial", names: "pinyin" },
  { code: "es", native: "Español", status: "partial", names: "pinyin" },
  { code: "de", native: "Deutsch", status: "partial", names: "pinyin" },
  { code: "fr", native: "Français", status: "partial", names: "pinyin" },
  { code: "it", native: "Italiano", status: "partial", names: "pinyin" },
  { code: "pt", native: "Português", status: "partial", names: "pinyin" },
  { code: "nl", native: "Nederlands", status: "partial", names: "pinyin" },
  { code: "pl", native: "Polski", status: "partial", names: "pinyin" },
  { code: "th", native: "ไทย", status: "partial", names: "pinyin" },
  { code: "vi", native: "Tiếng Việt", status: "partial", names: "pinyin" },
  { code: "id", native: "Bahasa Indonesia", status: "partial", names: "pinyin" },
];

// 按需加载：选了这门语言才下载那份词典（Vite 会拆成单独的小文件）。英 / 马随主包（i18n.ts 里直接引用）。
export const LAZY: Record<string, () => Promise<{ default: Record<string, string> }>> = {
  ja: () => import("./locales/ja"),
  ko: () => import("./locales/ko"),
  es: () => import("./locales/es"),
  de: () => import("./locales/de"),
  fr: () => import("./locales/fr"),
  it: () => import("./locales/it"),
  pt: () => import("./locales/pt"),
  nl: () => import("./locales/nl"),
  pl: () => import("./locales/pl"),
  th: () => import("./locales/th"),
  vi: () => import("./locales/vi"),
  id: () => import("./locales/id"),
};

export function isLang(x: unknown): x is string {
  return typeof x === "string" && LANGS.some((l) => l.code === x);
}

/** 地址栏 ?lang= 认出的界面语言（官网各语言链接直达公开演示版）：上面 15 种里的任一（大小写不论；「pt-BR」「zh_CN」这类
 *  带地区的取前半）；没有 / 认不出 → null。纯函数（只在公开演示版里用·正常构建摇树删掉）。 */
export function urlLang(search: string): string | null {
  try {
    const raw = new URLSearchParams(search || "").get("lang");
    if (!raw) return null;
    const v: string = raw.trim().toLowerCase().replace(/_/g, "-");
    const head = v.split("-")[0];
    if (isLang(v)) return v;
    return head && isLang(head) ? head : null;
  } catch { return null; }
}

export function langInfo(code: string): LangInfo | undefined {
  return LANGS.find((l) => l.code === code);
}
