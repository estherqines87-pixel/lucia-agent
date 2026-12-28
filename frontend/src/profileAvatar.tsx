// 个人资料：模块级 store + 头像组件（对标 Claude 个人资料）。
// · store：我的 profile（订阅模式）——面板保存后右上角头像/名字即时刷新；换 token（换人登录）自动重拉。
// · 头像三态：上传（可能是动态 WebP）/ 内置动态表情（Noto Animated Emoji·CC BY 4.0）/ 无 → 首字母圆。
// · 动态头像默认播放；系统「减少动态效果」只显示静态首帧；列表场景 hoverPlay=只在悬停时播放（防满屏乱动）。
// · 上传头像需鉴权：fetch→blob→objectURL（<img> 带不了 X-Session-Token）。
import { useEffect, useState, useSyncExternalStore, type CSSProperties } from "react";
import { fetchAvatarBlobUrl, hasBackend, isLoggedIn, profileApi, sessionToken } from "./api";

export type AvatarInfo =
  | null
  | { kind: "upload"; url: string; still_url?: string; animated?: boolean }
  | { kind: "preset"; preset: string; animated?: boolean };

export type Profile = {
  user_id?: number; account?: string; role?: string; enterprise_id?: number | string | null;
  display_name: string; preferred_name: string; job_role: string; personal_instructions: string;
  limits?: { display_name?: number; preferred_name?: number; instructions?: number };
  job_roles?: string[]; avatar: AvatarInfo; updated_at?: string | null; flagged?: boolean;
  /** 仅前端：演示态本地预览（dataURL / objectURL）——真实态由后端 url 取 */
  _localUrl?: string; _localStill?: string;
};

// ── 内置动态表情（vite 指纹化·桌面 file:// 也能用）──
const _presetFiles = import.meta.glob("./assets/avatar-presets/*.webp", { eager: true, query: "?url", import: "default" }) as Record<string, string>;
export const PRESETS: { code: string; anim: string; still: string }[] = (() => {
  const anim: Record<string, string> = {}; const still: Record<string, string> = {};
  for (const [p, url] of Object.entries(_presetFiles)) {
    const f = p.split("/").pop() || "";
    if (f.endsWith(".still.webp")) still[f.slice(0, -".still.webp".length)] = url;
    else if (f.endsWith(".webp")) anim[f.slice(0, -".webp".length)] = url;
  }
  return Object.keys(anim).filter((c) => still[c]).sort(PRESET_ORDER_CMP).map((code) => ({ code, anim: anim[code], still: still[code] }));
})();
function PRESET_ORDER_CMP(a: string, b: string): number {
  const ord = ["1f60a", "1f60e", "1f929", "1f973", "1f680", "1f31f", "1f431", "1f415", "1f43c", "1f98a", "1f427", "2615",
    "1f308", "2764_fe0f", "1f389", "1f4da", "1f30f", "1f331"];
  const ia = ord.indexOf(a), ib = ord.indexOf(b);
  return (ia < 0 ? 99 : ia) - (ib < 0 ? 99 : ib) || a.localeCompare(b);
}
export function presetUrl(code: string, still = false): string {
  const p = PRESETS.find((x) => x.code === code);
  return p ? (still ? p.still : p.anim) : "";
}

// ── 减少动态效果（系统设置）──
const _rmq = typeof window !== "undefined" && window.matchMedia ? window.matchMedia("(prefers-reduced-motion: reduce)") : null;
export function useReducedMotion(): boolean {
  return useSyncExternalStore(
    (cb) => { if (!_rmq) return () => { /* none */ }; _rmq.addEventListener?.("change", cb); return () => _rmq.removeEventListener?.("change", cb); },
    () => !!_rmq?.matches, () => false,
  );
}

// ── store ──
export const EMPTY_PROFILE: Profile = { display_name: "", preferred_name: "", job_role: "", personal_instructions: "", avatar: null };
type StoreState = { profile: Profile | null; loading: boolean; unsupported: boolean; error: string; demo: boolean };
let _st: StoreState = { profile: null, loading: false, unsupported: false, error: "", demo: false };
let _for = "\u0000";   // 已加载对应的 token（演示="demo"）
let _inflight: Promise<void> | null = null;
const _subs = new Set<() => void>();
function _emit() { _subs.forEach((f) => f()); }
function _set(p: Partial<StoreState>) { _st = { ..._st, ...p }; _emit(); }
export function isRealSession(demo?: boolean): boolean { return !demo && hasBackend() && isLoggedIn(); }

/** 确保 store 对应当前会话（演示/真实·换 token 重拉）。重复调用只打一次。 */
export function ensureProfile(demo?: boolean): Promise<void> {
  const real = isRealSession(demo);
  const key = real ? sessionToken() : "demo";
  if (_for === key && (_st.profile || _st.unsupported || _inflight)) return _inflight || Promise.resolve();
  _for = key;
  if (!real) { _set({ profile: { ...EMPTY_PROFILE, account: "138****8888", role: "boss", enterprise_id: 10086 }, loading: false, unsupported: false, error: "", demo: true }); return Promise.resolve(); }
  _set({ profile: null, loading: true, unsupported: false, error: "", demo: false });
  _inflight = profileApi.get()
    .then((p: any) => { if (_for === key) _set({ profile: normalizeProfile(p), loading: false }); })
    .catch((e: any) => {
      if (_for !== key) return;
      _set({ loading: false, unsupported: e?.status === 404, error: e?.status === 404 ? "" : (e?.detail || "") });
    })
    .finally(() => { _inflight = null; });
  return _inflight;
}
export function reloadProfile(demo?: boolean): Promise<void> { _for = "\u0000"; return ensureProfile(demo); }
export function normalizeProfile(p: any): Profile {
  return {
    ...EMPTY_PROFILE, ...(p || {}),
    display_name: String(p?.display_name || ""), preferred_name: String(p?.preferred_name || ""),
    job_role: String(p?.job_role || ""), personal_instructions: String(p?.personal_instructions || ""),
    avatar: (p?.avatar && typeof p.avatar === "object") ? p.avatar : null,
  };
}
/** 面板保存/换头像后写回（右上角即时刷新）。 */
export function putProfile(p: Partial<Profile>) { _set({ profile: { ...(_st.profile || EMPTY_PROFILE), ...p } }); }
export function useProfileStore(): StoreState {
  return useSyncExternalStore((cb) => { _subs.add(cb); return () => { _subs.delete(cb); }; }, () => _st, () => _st);
}

// ── 头像图片地址解析 ──
/** 头像 → {anim, still}（真实上传头像返回 objectURL·异步）。 */
function useAvatarSrc(avatar: AvatarInfo, localUrl?: string, localStill?: string): { anim: string; still: string } {
  const [src, setSrc] = useState<{ anim: string; still: string }>({ anim: "", still: "" });
  const key = avatar ? (avatar.kind === "preset" ? `p:${avatar.preset}` : `u:${avatar.url}|${avatar.still_url || ""}`) : `l:${localUrl || ""}`;
  useEffect(() => {
    let alive = true;
    if (localUrl) { setSrc({ anim: localUrl, still: localStill || localUrl }); return; }
    if (!avatar) { setSrc({ anim: "", still: "" }); return; }
    if (avatar.kind === "preset") { setSrc({ anim: presetUrl(avatar.preset), still: presetUrl(avatar.preset, true) }); return; }
    const a = fetchAvatarBlobUrl(avatar.url);
    const s = avatar.still_url && avatar.animated ? fetchAvatarBlobUrl(avatar.still_url) : a;
    Promise.all([a, s]).then(([au, su]) => { if (alive) setSrc({ anim: au, still: su }); }).catch(() => { if (alive) setSrc({ anim: "", still: "" }); });
    return () => { alive = false; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key, localStill]);
  return src;
}

function initialOf(name: string): string {
  const s = (name || "").trim();
  if (!s) return "·";
  const ch = Array.from(s)[0] || "·";
  return ch.toUpperCase();
}

type BaseProps = {
  size: number; name: string; avatar: AvatarInfo; localUrl?: string; localStill?: string;
  hoverPlay?: boolean; bg?: string; color?: string; fontSize?: number; style?: CSSProperties; title?: string; tag?: string;
};
/** 任意用户头像（列表/卡片用）：hoverPlay=只在悬停播放；系统减少动态效果=只显示静态首帧。 */
export function AnyUserAvatar({ size, name, avatar, localUrl, localStill, hoverPlay, bg, color, fontSize, style, title, tag }: BaseProps) {
  const reduced = useReducedMotion();
  const [hover, setHover] = useState(false);
  const { anim, still } = useAvatarSrc(avatar, localUrl, localStill);
  const play = !reduced && (!hoverPlay || hover);
  const src = play ? anim : (still || anim);
  const box: CSSProperties = { width: size, height: size, borderRadius: "50%", flex: "0 0 auto", overflow: "hidden",
    display: "inline-flex", alignItems: "center", justifyContent: "center", boxSizing: "border-box", ...style };
  const isPreset = avatar?.kind === "preset" && !localUrl;
  return (
    <span title={title} data-qk-avatar={tag} onMouseEnter={hoverPlay ? () => setHover(true) : undefined} onMouseLeave={hoverPlay ? () => setHover(false) : undefined}
      style={src ? { ...box, background: isPreset ? "#f6f5f9" : "#f1eff6" } : { ...box, background: bg || "#6d28d9", color: color || "#fff",
        fontSize: fontSize || Math.round(size * 0.43), fontWeight: 700 }}>
      {src
        ? <img src={src} alt="" draggable={false} style={{ width: isPreset ? "84%" : "100%", height: isPreset ? "84%" : "100%", objectFit: "cover", display: "block" }} />
        : initialOf(name)}
    </span>
  );
}

/** 当前用户头像（右上角等）：读 store；没头像=首字母圆（沿用调用方给的底色）。 */
export function MyAvatar({ size, fallback, demo, bg, color, fontSize, style }: { size: number; fallback: string; demo?: boolean; bg?: string; color?: string; fontSize?: number; style?: CSSProperties }) {
  const st = useProfileStore();
  useEffect(() => { ensureProfile(demo); }, [demo]);
  const p = st.profile;
  const name = (p?.display_name || "").trim() || fallback;
  return <AnyUserAvatar size={size} name={name} avatar={p?.avatar || null} localUrl={p?._localUrl} localStill={p?._localStill}
    bg={bg} color={color} fontSize={fontSize} style={style} tag="me" />;
}

/** 当前用户显示名：个人资料的全名优先，空则 fallback。 */
export function MyName({ fallback, demo }: { fallback: string; demo?: boolean }) {
  const st = useProfileStore();
  useEffect(() => { ensureProfile(demo); }, [demo]);
  const n = (st.profile?.display_name || "").trim();
  return <>{n || fallback}</>;
}
