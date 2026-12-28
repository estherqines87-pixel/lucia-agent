// 朗读 / 开车模式的纯逻辑。不 import 任何东西：node 能直接跑测试。
//
// ① 开车模式只认「新出现的、写完的 AI 回复」：原来按「消息条数 + 末条长度 + 末尾 40 字」判变化——
//    用户每发一句（条数变了）就把上一条回复重念一遍；切会话念旧回答；流式输出停顿 1.5 秒就念半截。
//    现在：只数写完的 AI 回复（不是用户、不是任务卡、不是流式中间稿——中间稿带 tid）；打开 / 切换会话时把已有的全记为念过；
//    条数比上次多了才念最新那一条。
// ② 设备自带朗读只用本机声音（localService===true）：浏览器的「远程声音」（如 Chrome 的在线声音）会把回复原文发到第三方
//    服务器合成——资料出了客户机。挑不到本机声音就不读并说明。语言按界面语言挑对应的声音（原来新加的语言一律用中文声音）。

export type SpeakMsg = { role?: string; text?: string; kind?: string; tid?: string };

/** 一条写完的 AI 回复：不是用户、不是任务卡、不是流式中间稿（中间稿带 tid）、有字。 */
export function isFinalAi(m: SpeakMsg | null | undefined): boolean {
  return !!m && m.role !== "user" && m.kind !== "tasks" && !m.tid && !!(m.text || "").trim();
}

export function countFinal(msgs: SpeakMsg[] | null | undefined): number {
  return (msgs || []).filter(isFinalAi).length;
}

export type AutoState = { conv: string | null; n: number } | null;

/** 开车模式每次渲染算一次：返回新状态 + 这次要念的文字（null＝不念）。 */
export function nextAuto(prev: AutoState, conv: string | null, msgs: SpeakMsg[] | null | undefined): { state: AutoState; speak: string | null } {
  const list = msgs || [];
  const n = countFinal(list);
  if (prev === null || prev.conv !== conv) return { state: { conv, n }, speak: null };   // 打开 / 切换会话：已有的不念
  if (n <= prev.n) return { state: { conv, n }, speak: null };                          // 没有新回复（或删了消息）
  const last = [...list].reverse().find(isFinalAi);
  return { state: { conv, n }, speak: last ? String(last.text || "") : null };
}

// 界面语言 → 朗读用的语言标签（新语言照这里加一行；没登记的按代码原样）
export const LANG_TAG: Record<string, string> = {
  zh: "zh-CN", en: "en-US", ms: "ms-MY", ja: "ja-JP", ko: "ko-KR", es: "es-ES", de: "de-DE", fr: "fr-FR", it: "it-IT",
  pt: "pt-PT", nl: "nl-NL", pl: "pl-PL", th: "th-TH", vi: "vi-VN", id: "id-ID",
};

export function langTag(code: string): string {
  return LANG_TAG[code] || code || "zh-CN";
}

export type VoiceLike = { lang: string; localService: boolean; default?: boolean; name?: string };

const _norm = (l: string): string => String(l || "").toLowerCase().replace(/_/g, "-");

/** 只在本机声音里挑：同语言同地区优先，其次同语言（如 zh-TW 读中文）；一个本机声音都对不上 → null（不读）。 */
export function pickLocalVoice<V extends VoiceLike>(voices: readonly V[] | null | undefined, tag: string): V | null {
  const want = _norm(tag);
  const base = want.split("-")[0];
  const local = (voices || []).filter((v) => v && v.localService === true);
  const exact = local.filter((v) => _norm(v.lang) === want);
  if (exact.length) return exact.find((v) => v.default) || exact[0];
  const same = local.filter((v) => _norm(v.lang).split("-")[0] === base);
  if (same.length) return same.find((v) => v.default) || same[0];
  return null;
}
