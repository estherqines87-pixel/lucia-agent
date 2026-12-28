// AI 用语音回答·网页 / 桌面那一半。「朗读」：先请服务器本机合成（/api/dashboard/tts·资料不出客户机）；本机没有这个语种
// 的声音 / 语音回答关着 / 没连后端→ 用设备自带的朗读（浏览器 speechSynthesis·在用户自己设备上合成·不经过任何服务器）。
// 「开车模式」：开着时每来一条新回复自动朗读（只记在这台设备上·localStorage）。只念回复正文（已经过价格红线出口）；不用
// 原生弹框；按钮文字三语进词典。
import { useEffect, useRef, useState } from "react";
import { getApiBase, sessionToken } from "./api";
import { getLang, t, useLang } from "./i18n";
// 开车模式只认新出现的写完的回复 / 设备朗读只用本机声音、按界面语言挑声音
import { langTag, nextAuto, countFinal, pickLocalVoice, type AutoState, type SpeakMsg } from "./speakLogic";

const AUTO_KEY = "qk_auto_speak";
let _audio: HTMLAudioElement | null = null;
let _url = "";
const _subs = new Set<(on: boolean) => void>();
let _playing = false;

function setPlaying(on: boolean) { _playing = on; _subs.forEach((f) => { try { f(on); } catch { /* 订阅方出错不影响播放 */ } }); }
// 最近一次「没读成」的原因（中文原文·显示处 t()；开车模式自动朗读时没有按钮可提示 → 开关下面显示一行）
let _miss = "";
const _missSubs = new Set<(m: string) => void>();
function setMiss(m: string) { _miss = m; _missSubs.forEach((f) => { try { f(m); } catch { /* 忽略 */ } }); }
export function useSpeakMiss(): string {
  const [m, setM] = useState(_miss);
  useEffect(() => { _missSubs.add(setM); return () => { _missSubs.delete(setM); }; }, []);
  return m;
}

export function stopSpeaking(): void {
  try { _audio?.pause(); } catch { /* 忽略 */ }
  if (_url) { try { URL.revokeObjectURL(_url); } catch { /* 忽略 */ } }
  _audio = null; _url = "";
  try { window.speechSynthesis?.cancel(); } catch { /* 忽略 */ }
  setPlaying(false);
}

/** 设备上的声音清单：Chrome 第一次取常是空的，要等 voiceschanged（最多等 1 秒）。 */
function deviceVoices(): Promise<SpeechSynthesisVoice[]> {
  const ss = window.speechSynthesis;
  const now = ss.getVoices();
  if (now.length) return Promise.resolve(now);
  return new Promise((res) => {
    let done = false;
    const fin = () => { if (done) return; done = true; try { ss.removeEventListener("voiceschanged", fin); } catch { /* 忽略 */ } res(ss.getVoices()); };
    try { ss.addEventListener("voiceschanged", fin); } catch { /* 老浏览器 */ }
    window.setTimeout(fin, 1000);
  });
}

function plain(text: string): string {
  return (text || "").replace(/```[\s\S]*?```/g, " ").replace(/https?:\/\/\S+/g, " ").replace(/[*_`#>|]/g, " ").replace(/\s+/g, " ").trim().slice(0, 1200);
}

/** 念一段回复：本机合成 → 设备自带朗读（只用本机声音）→ 都不行返回 "none" / "novoice"（设备没有这门语言的本机声音）。 */
export async function speakText(text: string): Promise<"local" | "device" | "none" | "novoice"> {
  stopSpeaking();
  const words = plain(text);
  if (!words) return "none";
  const base = getApiBase();
  if (base) {
    try {
      const headers: Record<string, string> = { "Content-Type": "application/json" };
      const tok = sessionToken(); if (tok) headers["X-Session-Token"] = tok;
      const r = await fetch(`${base}/api/dashboard/tts`, { method: "POST", headers, credentials: "include",
        body: JSON.stringify({ text: words.slice(0, 4000) }) });
      if (r.ok) {
        const blob = await r.blob();
        _url = URL.createObjectURL(blob);
        _audio = new Audio(_url);
        _audio.onended = () => stopSpeaking();
        _audio.onerror = () => stopSpeaking();
        setPlaying(true);
        await _audio.play();
        setMiss("");
        return "local";
      }
    } catch { /* 本机合成不可用 → 设备自带朗读 */ }
  }
  try {
    if ("speechSynthesis" in window) {
      // 只用本机声音：远程声音会把回复原文发到第三方服务器合成（资料出客户机）。挑不到 → 不读，并说明（不悄悄退回远程声音）
      const v = pickLocalVoice(await deviceVoices(), langTag(getLang()));
      if (!v) {
        setPlaying(false);
        setMiss("这台设备没有这门语言的本机朗读声音，所以没有朗读（不会把内容发到网上合成）。");
        return "novoice";
      }
      const u = new SpeechSynthesisUtterance(words);
      u.voice = v;
      u.lang = v.lang;
      u.onend = () => setPlaying(false);
      u.onerror = () => setPlaying(false);
      setPlaying(true);
      window.speechSynthesis.speak(u);
      setMiss("");
      return "device";
    }
  } catch { /* 设备不支持朗读 */ }
  setPlaying(false);
  setMiss("这台设备不支持朗读。");
  return "none";
}

function usePlaying(): boolean {
  const [on, setOn] = useState(_playing);
  useEffect(() => { _subs.add(setOn); return () => { _subs.delete(setOn); }; }, []);
  return on;
}

export function autoSpeakOn(): boolean { try { return localStorage.getItem(AUTO_KEY) === "1"; } catch { return false; } }

/** 回复气泡旁的「朗读 / 停止」。 */
export default function SpeakButton({ text, color }: { text: string; color?: string }) {
  useLang();
  const playing = usePlaying();
  const [mine, setMine] = useState(false);
  const [why, setWhy] = useState("");   // 这一次没读成的原因（本机没有这门语言的声音 / 设备不支持）——显示几秒
  useEffect(() => { if (!why) return; const h = window.setTimeout(() => setWhy(""), 8000); return () => window.clearTimeout(h); }, [why]);
  if (!text || !text.trim()) return null;
  const on = playing && mine;
  return (<>
    <button type="button" aria-label={on ? t("停止朗读") : t("朗读")} title={on ? t("停止朗读") : t("朗读")}
      onClick={() => {
        if (on) { stopSpeaking(); setMine(false); return; }
        setMine(true); setWhy("");
        void speakText(text).then((r) => { if (r === "none" || r === "novoice") { setMine(false); setWhy(_miss); } });
      }}
      style={{ marginTop: 8, border: "none", background: "transparent", color: color || "#6b6878", cursor: "pointer",
        fontSize: 12.5, padding: "2px 0", display: "inline-flex", alignItems: "center", gap: 5, fontFamily: "inherit" }}>
      <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
        {on ? <path d="M7 7h10v10H7z" /> : <><path d="M4 9h4l5-4v14l-5-4H4z" /><path d="M16.5 8.5a5 5 0 0 1 0 7M19 6a8.5 8.5 0 0 1 0 12" /></>}
      </svg>
      {on ? t("停止朗读") : t("朗读")}
    </button>
    {why && <span role="status" style={{ marginLeft: 8, fontSize: 12, color: color || "#6b6878" }}>{t(why)}</span>}
  </>);
}

/** 开车模式开关（只记在这台设备上）。 */
export function AutoSpeakToggle({ color }: { color?: string }) {
  useLang();
  const [on, setOn] = useState(autoSpeakOn());
  const miss = useSpeakMiss();
  return (<>
    <label style={{ display: "inline-flex", alignItems: "center", gap: 6, fontSize: 12, color: color || "#6b6878", cursor: "pointer", padding: "0 8px" }}>
      <input type="checkbox" checked={on} onChange={(e) => {
        const v = e.target.checked; setOn(v);
        try { localStorage.setItem(AUTO_KEY, v ? "1" : "0"); } catch { /* 存不下：只这次有效 */ }
        if (!v) stopSpeaking();
      }} />
      {t("开车模式：新回复自动朗读")}
    </label>
    {on && miss && <span role="status" style={{ fontSize: 12, color: color || "#6b6878", padding: "0 8px" }}>{t(miss)}</span>}
  </>);
}

/** 开车模式：当前会话里多出一条写完的 AI 回复才念（流式中间稿、任务卡、用户消息都不算）；打开 / 切换会话时已有的回复不念。
 *  conv＝当前会话编号（切会话即重置）。逻辑在 speakLogic.nextAuto（node 测试真跑）。 */
export function useAutoSpeak(msgs: SpeakMsg[], conv?: string | null): void {
  const st = useRef<AutoState>(null);
  const n = countFinal(msgs);
  useEffect(() => {
    const r = nextAuto(st.current, conv ?? null, msgs);
    st.current = r.state;
    if (r.speak && autoSpeakOn()) void speakText(r.speak);
  }, [n, conv]);   // eslint-disable-line react-hooks/exhaustive-deps
}
