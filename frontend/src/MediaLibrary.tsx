// 素材库 + 素材识别点选（专业视频全做）内容中心里的一个入口（列表页右上「素材库」）；两壳共享（ContentCenter 本身就是两
// 壳共享组件·只吃 .qs 色令牌）。
// · 后台自动识别每个素材（机型 / 色彩 / 帧率 / 画面 / 音频 / 时间码 / 拍摄日期 / 粗化地点）→ 这里按 日期 / 机型 / 项目 / 横竖 / 色彩 / 帧率 分组与筛选；
// · 每个格子一行小标签「Sony FX3 · S-Log3 · 4K 120fps → 需要慢放」；识别不准 / 认不出的标「待确认」，点开手动选：
//   品牌 → 型号 + 色彩 / 帧率意图 / 镜头 三个开关，勾「同机型同设置以后自动套用」= 企业级记住（后端 media_probe_choices）；
// · 人工点选不改草稿内容（不回草稿·不动内容指纹·审批照旧有效）——只影响之后成片怎么处理这段素材。
// 铁律同内容中心：按钮只做确定性动作（不经 AI）；文件一律带鉴权 fetch 成 blob；可见范围以后端为准（员工只看自己的草稿）；
// 地点只显示后端粗化后的坐标（约 1 公里）。
// 素材整理（MediaSift.tsx）：镜头分段 / 废片（标错了）/ 重复分组（保留这个）/ 画面标签 / 讲话转写 + 搜索框（画面·讲话）；
// 人脸不做。演示模式（未连后端）：行业中性的演示素材，点选只改本页状态，不发请求。
import { useEffect, useMemo, useState, type CSSProperties } from "react";
import { contentFileUrl, hasBackend, mediaLibraryApi, type MediaProbeChoiceBody } from "./api";
import { getLang, t, td, tf, tKnown, useLang, tn } from "./i18n";
import { dayLabel, toDate } from "./listKit";
import { QsBtn, QsCard, QsLink, QsModal, QsSkelRow, QsX } from "./SysUI";
import SegSlide from "./SegSlide";
import { AI_REASON, AssetSheet, DEMO_SIFT, DupGroups, HitLine, demoDupGroups, demoQueryMatch, siftBadges, tagLabel,
  type DupGroup, type DupMember, type Hit, type SiftSum } from "./MediaSift";
import "./medialib.css";
import PhotoCheck from "./PhotoCheck";   // C10-2 拍照认商品 / 现场照片检查

// ── 类型（以后端 media_library.item_view / media_probe.resolve 为准）────────────────────────
type Det = { value?: any; conf?: string; rule?: string; evidence?: string; source?: string; label?: string; family?: string;
  suspect?: string | null; factor?: number; to_fps?: string };
export type LibEff = { kind?: string; camera?: Det & { brand?: string; brand_label?: string; model?: string; model_label?: string };
  color?: Det; speed?: Det; lens?: Det; orientation?: Det; spherical?: Det; audio_float?: Det; timecode?: Det; vfr?: Det; raw?: Det;
  res?: string; fps_label?: string; needs_confirm?: string[]; label?: string };
export type LibItem = { draft_id: number; draft_title: string; draft_status?: string; media_id: string; kind: string; label?: string;
  size?: number | null; dur?: number | null; w?: number | null; h?: number | null; added_at?: string | null; thumb_url?: string | null;
  state: string; error?: string; eff?: LibEff | null; date?: string; date_source?: string; keys: Record<string, string>;
  can_remember?: boolean; src?: string; fmt_label?: string; transcode?: string;
  sift?: SiftSum | null; hits?: Hit[];           // 素材整理摘要 + 搜索命中（旧后端没有 = 不显示）
  // 代理文件（4K 及以上 / 高码率 / 只有增强版引擎能解的视频·素材库里播放用·成片仍用原片）；不需要代理 = null
  proxy?: { state: string; label: string; reason?: string; url?: string | null } | null };
type Facet = { key: string; label: string; n: number };
type LibResp = { items: LibItem[]; groups: Facet[]; facets: Record<string, Facet[]>; total: number; pending: number; confirm?: number;
  group: string; truncated?: boolean; sift?: { waste: number; dup_groups: number; speech: number; pending: number };
  dup_groups?: DupGroup[]; ai?: { tier: string; reason: string } };
type Opt = { key: string; label: string; family?: string; brands?: string[]; models?: string[] };
export type LibMeta = { brands: Opt[]; colors: Opt[]; speeds: Opt[]; lenses: Array<{ value: number; label: string }>; rules: Record<string, string>;
  unavailable?: string[]; gps?: string };
type Pick = { camera?: { brand: string; model: string }; color?: string; speed?: string; lens?: number };
// can_set_preset：「同机型同设置以后自动套用」只有老板、经理能设（旧后端没有这个字段 → 按能设处理）
type Detail = { item: LibItem; probe: any; choice: Pick; preset: { choice: Pick; label: string; set_by_name?: string } | null; settings_label: string; can_set_preset?: boolean };
type Toast = (m: string) => void;

const GROUPS: Array<[string, string]> = [["date", "日期"], ["camera", "机型"], ["draft", "项目"], ["orientation", "横竖"], ["color", "色彩"], ["fps", "帧率"]];
const ORI: Record<string, string> = { landscape: "横拍", portrait: "竖拍", square: "方形", "": "方向未知" };
const KIND: Record<string, string> = { video: "视频", image: "照片", audio: "音频", transcode: "需要转码" };
const CONF: Record<string, string> = { high: "可信度高", medium: "可信度中", low: "可信度低" };
const SRC: Record<string, string> = { auto: "自动识别", remembered: "按同机型记忆", manual: "人工选择" };
const HIGH_FPS = 90;
// 中文用全角标点，英/马用半角（「现在：…（自动识别）」→ "Now: … (Automatic)"）
const punct = () => (getLang() === "zh" ? { c: "：", o: "（", e: "）" } : { c: ": ", o: " (", e: ")" });

// ── 一行小标签（三语：固定词走词典·机型名/型号原样）────────────────────────────────
function shortColor(c: Det): string {
  const lb = String(c.label || "");
  return String(c.value || "").startsWith("slog") ? lb.split(" · ")[0] : td(lb);
}
export function probeLine(it: LibItem): { who: string; parts: string[]; act: string; warn: boolean; busy: boolean } {
  if (it.state === "pending") return { who: "", parts: [t("识别中…")], act: "", warn: false, busy: true };
  // 读不出来的视频 RAW / 全景原片（partial）没进「识别成功」也有机型（低置信）与 RAW 标识——有就照样显示
  if (!it.eff) return { who: "", parts: [t("没认出来，可以手动选")], act: "", warn: it.kind !== "transcode", busy: it.state === "retrying" };
  const e = it.eff;
  const cam = e.camera || {};
  const who = [cam.brand_label ? td(cam.brand_label) : "", cam.model_label || cam.model || ""].filter(Boolean).join(" ") || t("未识别机型");
  const parts: string[] = [];
  if (e.color?.value && e.color.value !== "sdr") parts.push(shortColor(e.color));
  if (it.kind === "image") { if (it.w && it.h) parts.push(`${it.w}×${it.h}`); }
  else { const rf = [e.res, e.fps_label ? `${e.fps_label}fps` : ""].filter(Boolean).join(" "); if (rf) parts.push(rf); }
  const lens = Number(e.lens?.value || 1);
  if (Math.abs(lens - 1) > 0.01) parts.push(tf("变形 ×{n}", { n: lens }));
  if (e.orientation?.value === "portrait") parts.push(t("竖拍"));
  if (e.spherical?.value === "equirect" || e.spherical?.value === "cubemap") parts.push("360°");
  if (e.spherical?.value === "unstitched") parts.push(t("全景原片（需拼接）"));
  if (e.raw?.value === "video_raw") parts.push(t("视频 RAW"));
  if (e.raw?.value === "photo_raw") parts.push(t("照片 RAW"));
  if (e.audio_float?.value) parts.push(t("32bit 浮点录音"));
  const sp = e.speed?.value;
  if (sp === "already") parts.push(t("机内已变速"));
  if (sp === "timelapse") parts.push(t("延时"));
  return { who, parts, act: sp === "slowmo" ? t("需要慢放") : "", warn: !!(e.needs_confirm || []).length, busy: false };
}
export function ProbeTag({ it, block }: { it: LibItem; block?: boolean }) {
  useLang();
  const l = probeLine(it);
  return (
    <span className={`qk-ml-tag${block ? " block" : ""}${l.busy ? " busy" : ""}`}>
      {l.who && <b>{l.who}</b>}
      {l.parts.map((p, i) => <span key={i}>{(i || l.who) ? " · " : ""}{p}</span>)}
      {l.act && <em> → {l.act}</em>}
    </span>
  );
}

// ── 演示数据（行业中性·纯色几何占位图）──────────────────────────────────────────
const tile = (a: string, b: string, inner: string, w = 320, h = 200) => "data:image/svg+xml;utf8," + encodeURIComponent(
  `<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 ${w} ${h}'><defs><linearGradient id='g' x1='0' y1='0' x2='1' y2='1'>`
  + `<stop offset='0' stop-color='${a}'/><stop offset='1' stop-color='${b}'/></linearGradient></defs><rect width='${w}' height='${h}' fill='url(#g)'/>${inner}</svg>`);
const D_FLAT = tile("#8f8a93", "#a7a2a9", "<rect x='110' y='52' width='100' height='96' rx='14' fill='#c4c0c6'/><circle cx='160' cy='100' r='22' fill='#b3aeb5'/>");
const D_SKY = tile("#cfe0f2", "#e9eef5", "<path d='M0 150 L90 96 L160 130 L240 70 L320 120 V200 H0Z' fill='#9db6cf'/><path d='M0 170 L120 140 L210 160 L320 140 V200 H0Z' fill='#7d97b0'/>");
const D_SHELF = tile("#efe8dc", "#e2d6c3", "<rect x='40' y='40' width='240' height='14' rx='4' fill='#c9b79c'/><rect x='40' y='110' width='240' height='14' rx='4' fill='#c9b79c'/>"
  + "<rect x='60' y='60' width='40' height='50' rx='6' fill='#fff'/><rect x='120' y='70' width='60' height='40' rx='6' fill='#fff' opacity='.9'/><rect x='200' y='62' width='50' height='48' rx='6' fill='#fff'/>");
const D_HAND = tile("#f4e9ec", "#e8d3da", "<rect x='118' y='18' width='84' height='164' rx='18' fill='#fff' opacity='.94'/><rect x='132' y='40' width='56' height='92' rx='8' fill='#e6cfd6'/>", 200, 320);
const D_PACK = tile("#ece6f8", "#d8cdf0", "<rect x='96' y='60' width='128' height='96' rx='10' fill='#fff' opacity='.94'/><path d='M96 92h128' stroke='#c9bdea' stroke-width='8'/>");
const D_PHOTO = tile("#e8f0ee", "#d2e3de", "<circle cx='160' cy='100' r='52' fill='#fff' opacity='.92'/><circle cx='160' cy='100' r='24' fill='#bcd5ce'/>");
const D_DARK = tile("#1d1b22", "#2a2730", "", 200, 320);
const D_SCREEN = tile("#eef0f6", "#dde2ee", "<rect x='70' y='40' width='180' height='120' rx='10' fill='#fff'/><rect x='86' y='58' width='90' height='10' rx='5' fill='#cfd6e6'/><rect x='86' y='80' width='140' height='10' rx='5' fill='#e3e7f0'/>");
const _ago = (h: number) => new Date(Date.now() - h * 3600000).toISOString();
const _day = (h: number) => _ago(h).slice(0, 10);
const cam = (brand: string, brand_label: string, model: string, model_label: string, source = "auto") => ({ brand, brand_label, model, model_label, source, conf: "high" });
function demoItems(): LibItem[] {
  const mk = (o: Partial<LibItem> & { eff?: LibEff | null }): LibItem => {
    const e = o.eff || null;
    const c = e?.camera;
    return { draft_id: 0, media_id: "", kind: "video", state: "ok", can_remember: o.kind !== "image" && o.kind !== "audio", ...o,
      draft_title: tKnown(String(o.draft_title || "")),   // E5-3：演示素材所属稿名跟界面语言（与内容中心演示稿同一份词条）
      keys: { date: o.date || "", camera: c?.brand ? `${c.brand}|${c.model || ""}` : "", draft: String(o.draft_id || 0),
        orientation: String(e?.orientation?.value || ""), color: o.kind === "video" ? String(e?.color?.value || "") : "",
        fps: o.kind === "video" ? String(e?.fps_label || "") : (o.kind || ""), kind: o.kind || "video" } };
  };
  return [
    mk({ draft_id: 104, draft_title: "新品上架：30 秒看懂使用方法", media_id: "m_demo0000a4", label: "C0042.MP4", dur: 8.4, date: _day(2), added_at: _ago(2), src: D_FLAT,
      eff: { kind: "video", camera: cam("sony", "Sony", "ILME-FX3", "FX3"), color: { value: "slog3_sgamut3cine", label: "S-Log3 · S-Gamut3.Cine", family: "log", source: "remembered", conf: "high" },
        speed: { value: "slowmo", factor: 4, to_fps: "30000/1001", source: "auto", conf: "medium" }, lens: { value: 1, source: "auto", conf: "medium" },
        orientation: { value: "landscape" }, res: "4K", fps_label: "119.88", needs_confirm: ["speed"] } }),
    mk({ draft_id: 104, draft_title: "新品上架：30 秒看懂使用方法", media_id: "m_demo0000a5", label: "C0043.MP4", dur: 6.1, date: _day(2), added_at: _ago(2), src: D_FLAT,
      eff: { kind: "video", camera: cam("sony", "Sony", "ILME-FX3", "FX3"), color: { value: "slog3_sgamut3cine", label: "S-Log3 · S-Gamut3.Cine", family: "log", source: "remembered", conf: "high" },
        speed: { value: "slowmo", factor: 4, to_fps: "30000/1001", source: "remembered", conf: "high" }, lens: { value: 1, source: "auto", conf: "medium" },
        orientation: { value: "landscape" }, res: "4K", fps_label: "119.88", needs_confirm: [] } }),
    mk({ draft_id: 101, draft_title: "幕后花絮：一分钟看我们怎么打包发货", media_id: "m_demo0000d2", label: "IMG_4021.MOV", dur: 21.6, date: _day(26), added_at: _ago(74), src: D_HAND,
      eff: { kind: "video", camera: cam("apple", "Apple", "iPhone 16 Pro", "iPhone 16 Pro"), color: { value: "dolby_vision_hlg", label: "杜比视界（兼容 HLG）", family: "hdr", source: "auto", conf: "high" },
        speed: { value: "normal", source: "auto", conf: "medium" }, lens: { value: 1 }, orientation: { value: "portrait" }, res: "4K", fps_label: "30", needs_confirm: [] } }),
    mk({ draft_id: 106, draft_title: "门店一角：新到的收纳系列", media_id: "m_demo0000f3", label: "DJI_20261020_0007.MP4", dur: 9.2, date: _day(1), added_at: _ago(1), src: D_SKY,
      eff: { kind: "video", camera: cam("dji", "DJI", "Mini 5 Pro", "Mini 5 Pro"), color: { value: "unknown", label: "色彩待确认", family: "unknown", source: "auto", conf: "low", suspect: "log" },
        speed: { value: "normal", source: "auto", conf: "medium" }, lens: { value: 1 }, orientation: { value: "landscape" }, res: "4K", fps_label: "59.94", needs_confirm: ["color"] } }),
    mk({ draft_id: 106, draft_title: "门店一角：新到的收纳系列", media_id: "m_demo0000f4", label: "A001_C012.MOV", dur: 14.0, date: _day(1), added_at: _ago(1), src: D_SHELF,
      eff: { kind: "video", camera: cam("canon", "Canon", "Canon EOS R5m2", "EOS R5 Mark II"), color: { value: "unknown", label: "色彩待确认", family: "unknown", source: "auto", conf: "low", suspect: "log" },
        speed: { value: "normal", source: "auto", conf: "medium" }, lens: { value: 1.33, source: "auto", conf: "high" }, orientation: { value: "landscape" },
        res: "4K", fps_label: "23.976", needs_confirm: ["color"] } }),
    mk({ draft_id: 101, draft_title: "幕后花絮：一分钟看我们怎么打包发货", media_id: "m_demo0000d3", label: "PACK_SLOMO.MP4", dur: 4.8, date: _day(26), added_at: _ago(74), src: D_PACK,
      eff: { kind: "video", camera: cam("samsung", "Samsung", "SM-S948B", "SM-S948B"), color: { value: "sdr", label: "普通（SDR）", family: "sdr", source: "auto", conf: "medium" },
        speed: { value: "already", source: "auto", conf: "high" }, lens: { value: 1 }, orientation: { value: "portrait" }, res: "1080p", fps_label: "30", needs_confirm: [] } }),
    mk({ draft_id: 104, draft_title: "新品上架：30 秒看懂使用方法", media_id: "m_demo0000a6", kind: "audio", label: "ZOOM0003.WAV", dur: 31.2, date: _day(2), added_at: _ago(2),
      eff: { kind: "audio", camera: cam("zoom", "Zoom", "F3", "F3"), audio_float: { value: true }, timecode: { value: "10:21:04.000" }, needs_confirm: [] } }),
    mk({ draft_id: 104, draft_title: "新品上架：30 秒看懂使用方法", media_id: "m_demo0000a1", kind: "image", label: "IMG_4002.HEIC", w: 4032, h: 3024, date: _day(2), added_at: _ago(2), src: D_PHOTO,
      eff: { kind: "image", camera: cam("apple", "Apple", "iPhone 16 Pro", "iPhone 16 Pro"), orientation: { value: "landscape" }, res: "4K", needs_confirm: [] } }),
    mk({ draft_id: 103, draft_title: "周末店庆活动预告", media_id: "m_demo0000b4", label: "screen_record.mp4", dur: 12.0, date: _day(5), date_source: "upload", added_at: _ago(120), src: D_SCREEN,
      eff: { kind: "video", camera: { brand: "", brand_label: "", model: "", model_label: "", source: "auto", conf: "low" }, color: { value: "sdr", label: "普通（SDR）", family: "sdr", source: "auto", conf: "low" },
        speed: { value: "normal", source: "auto", conf: "medium" }, lens: { value: 1 }, orientation: { value: "landscape" }, res: "1080p", fps_label: "30", needs_confirm: [] } }),
    mk({ draft_id: 106, draft_title: "门店一角：新到的收纳系列", media_id: "m_demo0000f5", label: "C0051.MP4", dur: 7.0, date: _day(0), added_at: _ago(0.1), state: "pending", eff: null }),
    mk({ draft_id: 101, draft_title: "幕后花絮：一分钟看我们怎么打包发货", media_id: "m_demo0000a7", kind: "image", label: "IMG_4003.HEIC", w: 4032, h: 3024, date: _day(2), added_at: _ago(70), src: D_PHOTO,
      eff: { kind: "image", camera: cam("apple", "Apple", "iPhone 16 Pro", "iPhone 16 Pro"), orientation: { value: "landscape" }, res: "4K", needs_confirm: [] } }),
    mk({ draft_id: 106, draft_title: "门店一角：新到的收纳系列", media_id: "m_demo0000a8", label: "IMG_4025.MOV", dur: 2.1, date: _day(1), added_at: _ago(1), src: D_DARK,
      eff: { kind: "video", camera: cam("apple", "Apple", "iPhone 16 Pro", "iPhone 16 Pro"), color: { value: "sdr", label: "普通（SDR）", family: "sdr", source: "auto", conf: "medium" },
        speed: { value: "normal", source: "auto", conf: "medium" }, lens: { value: 1 }, orientation: { value: "portrait" }, res: "4K", fps_label: "30", needs_confirm: [] } }),
  ].map((x) => ({ ...x, sift: DEMO_SIFT[x.media_id] || null,
    // 代理文件：演示里 4K 视频都已生成（真实租户以后端为准）
    proxy: x.kind === "video" && x.eff?.res === "4K" ? { state: "ready", label: "已生成代理文件", reason: "resolution", url: null } : null }));
}
const DEMO_META: LibMeta = {
  brands: [{ key: "sony", label: "Sony", models: ["FX3", "FX30", "FX6", "BURANO", "A7S III", "A7 IV", "A7 V", "ZV-E1", "ZV-E10 II"] },
    { key: "canon", label: "Canon", models: ["EOS R5 Mark II", "EOS R6 Mark II", "EOS R6 Mark III", "EOS C50", "EOS C70", "EOS C400"] },
    { key: "nikon", label: "Nikon", models: ["Z8", "Z9", "Z6III", "ZR"] },
    { key: "dji", label: "DJI", models: ["Mavic 4 Pro", "Air 3S", "Mini 5 Pro", "Osmo Pocket 3", "Osmo Pocket 4", "Osmo Action 5 Pro", "Osmo Action 6", "Ronin 4D", "Inspire 3"] },
    { key: "apple", label: "Apple", models: ["iPhone 16 Pro", "iPhone 17 Pro", "iPhone 18 Pro"] },
    { key: "blackmagic", label: "Blackmagic", models: ["Pocket Cinema Camera 6K Pro", "PYXIS 6K", "PYXIS 12K", "URSA Cine 12K LF", "Blackmagic Camera App"] },
    { key: "panasonic", label: "Panasonic", models: [] }, { key: "fujifilm", label: "Fujifilm", models: [] }, { key: "gopro", label: "GoPro", models: [] },
    { key: "insta360", label: "Insta360", models: [] }, { key: "samsung", label: "Samsung", models: ["Galaxy S26 Ultra"] }, { key: "xiaomi", label: "Xiaomi", models: ["17 Ultra"] },
    { key: "huawei", label: "HUAWEI", models: ["Pura 80 Ultra"] }, { key: "oppo", label: "OPPO", models: ["Find X9 Ultra"] }, { key: "vivo", label: "vivo", models: ["X300 Ultra"] },
    { key: "google", label: "Google", models: [] }, { key: "zoom", label: "Zoom", models: ["F3"] }, { key: "other", label: "其他", models: [] }],
  colors: [{ key: "sdr", label: "普通（SDR）", brands: [] }, { key: "hlg", label: "HLG", brands: [] }, { key: "pq", label: "PQ（HDR10）", brands: [] },
    { key: "dolby_vision", label: "杜比视界", brands: ["apple"] }, { key: "slog3_sgamut3cine", label: "S-Log3 · S-Gamut3.Cine", brands: ["sony"] },
    { key: "slog3_sgamut3", label: "S-Log3 · S-Gamut3", brands: ["sony"] }, { key: "slog2", label: "S-Log2", brands: ["sony"] },
    { key: "clog3", label: "Canon Log 3", brands: ["canon"] }, { key: "clog2", label: "Canon Log 2", brands: ["canon"] }, { key: "clog", label: "Canon Log", brands: ["canon"] },
    { key: "nlog", label: "N-Log", brands: ["nikon"] }, { key: "vlog", label: "V-Log", brands: ["panasonic"] }, { key: "dlog", label: "D-Log", brands: ["dji"] },
    { key: "dlog_m", label: "D-Log M", brands: ["dji"] }, { key: "apple_log", label: "Apple Log", brands: ["apple"] }, { key: "apple_log2", label: "Apple Log 2", brands: ["apple"] },
    { key: "flog", label: "F-Log", brands: ["fujifilm"] }, { key: "flog2", label: "F-Log2", brands: ["fujifilm"] }, { key: "bmd_film", label: "Blackmagic Film", brands: ["blackmagic"] },
    { key: "ilog", label: "I-Log", brands: ["insta360"] }, { key: "log_other", label: "其他 Log", brands: [] }, { key: "as_is", label: "不确定（不调色）", brands: [] }],
  speeds: [{ key: "normal", label: "正常速度" }, { key: "slowmo", label: "慢放（按成片帧率放慢）" }, { key: "already", label: "机内已变速（不再变速）" }, { key: "timelapse", label: "延时摄影（不变速）" }],
  lenses: [1, 1.33, 1.5, 1.6, 1.8, 2].map((v) => ({ value: v, label: v === 1 ? "不是变形镜头" : `×${v}` })),
  rules: { R1: "文件里的机型字段", R3: "显示旋转与画面宽高", R4: "色彩传递特性为 HLG", R6: "杜比视界配置记录", R15: "高帧率素材，默认按慢放处理", R17: "采集帧率高于播放帧率，机内已变成慢动作",
    R19: "像素宽高比（SAR）不是 1:1", R25: "32bit 浮点录音", L1: "10bit 及以上素材，标准色彩字段不是 HLG/PQ；厂商 Log 标识在私有元数据里读不到", K1: "SAR 为 1:1", N1: "普通帧率，按正常速度" },
  gps: "coarse",
};
function demoDetail(it: LibItem): Detail {
  const v = it.kind === "video";
  const e = it.eff || {};
  const fps = Number(e.fps_label || 0);
  const pro = ["sony", "canon", "dji"].includes(String(e.camera?.brand || ""));   // 演示：这几台按 10bit 专业档
  const probe = it.state !== "ok" ? null : {
    kind: it.kind, ok: true, container: { label: v ? (String(it.label || "").toUpperCase().endsWith(".MOV") ? "MOV" : "MP4") : it.kind === "audio" ? "WAV" : "HEIC", duration: it.dur },
    camera: { make: e.camera?.brand_label, model: e.camera?.model },
    video: v ? { codec_label: pro ? "H.265" : "H.264", profile: pro ? (e.camera?.brand === "dji" ? "Main 10" : "Main 4:2:2 10") : "High", bit_depth: pro ? 10 : 8,
      chroma: pro && e.camera?.brand !== "dji" ? "4:2:2" : "4:2:0", display_width: e.orientation?.value === "portrait" ? 2160 : 3840,
      display_height: e.orientation?.value === "portrait" ? 3840 : 2160, sar: Math.abs(Number(e.lens?.value || 1) - 1) > 0.01 ? "4:3" : "1:1", vfr: false,
      fps: { label: e.fps_label }, color: { primaries: "bt709", transfer: e.color?.value === "dolby_vision_hlg" ? "arib-std-b67" : "bt709", matrix: "bt709" } } : null,
    audio: it.kind === "audio" ? [{ codec_label: "PCM 32bit 浮点", sample_rate: 48000, channels: 2, float: true }] : v ? [{ codec_label: "AAC", sample_rate: 48000, channels: 2, float: false }] : [],
    shot: { date: it.date, at: it.added_at, tz: "local" }, place: { lat: 31.23, lon: 121.47, precision_km: 1.1 },
    detect: { camera: { conf: "high", rule: "R1", evidence: `make=${e.camera?.brand_label || ""} model=${e.camera?.model || ""}` },
      ...(v ? { color: { conf: e.color?.conf || "low", rule: e.color?.value === "dolby_vision_hlg" ? "R6" : e.color?.value === "unknown" ? "L1" : "R1", evidence: e.color?.value === "unknown" ? "10bit transfer=bt709" : "" },
        speed: { conf: e.speed?.conf, rule: fps >= HIGH_FPS ? "R15" : e.speed?.value === "already" ? "R17" : "N1", evidence: `fps=${e.fps_label}` },
        lens: { conf: e.lens?.conf || "medium", rule: Math.abs(Number(e.lens?.value || 1) - 1) > 0.01 ? "R19" : "K1", evidence: "" } } : {}),
      ...(it.kind === "audio" ? { audio_float: { conf: "high", rule: "R25", evidence: "codec=pcm_f32le" } } : {}) },
    timecode: e.timecode?.value,
  };
  const choice: Pick = {};
  const preset = e.color?.source === "remembered" ? { choice: { color: e.color.value, ...(e.speed?.source === "remembered" ? { speed: e.speed.value } : {}) } as Pick,
    label: "Sony FX3 · H.265 10bit 4:2:2 · 3840×2160 · 119.88fps", set_by_name: "Olivia Hayes" } : null;
  return { item: it, probe, choice, preset, can_set_preset: true, settings_label: v ? `${e.camera?.brand_label || t("未识别机型")} ${e.camera?.model_label || ""} · ${e.res || ""} · ${e.fps_label || ""}fps` : "" };
}
function demoApply(it: LibItem, p: Pick): LibItem {
  const e: LibEff = JSON.parse(JSON.stringify(it.eff || {}));
  const col = DEMO_META.colors.find((c) => c.key === p.color);
  if (p.camera) { const b = DEMO_META.brands.find((x) => x.key === p.camera!.brand); e.camera = { ...e.camera, brand: p.camera.brand, brand_label: b?.label || "", model: p.camera.model, model_label: p.camera.model, source: "manual" }; }
  if (col) e.color = { value: col.key, label: col.label, source: "manual", conf: "high" };
  if (p.speed) e.speed = { value: p.speed, source: "manual", conf: "high" };
  if (p.lens != null) e.lens = { value: p.lens, source: "manual", conf: "high" };
  e.needs_confirm = (e.needs_confirm || []).filter((a) => !(a in p));
  return { ...it, eff: e, keys: { ...it.keys, color: String(e.color?.value || ""), camera: e.camera?.brand ? `${e.camera.brand}|${e.camera.model || ""}` : "" } };
}
let _demoStore: LibItem[] | null = null;
const demoStore = (): LibItem[] => (_demoStore ||= demoItems());

// 需要会话的缩略图 → objectURL（演示图是 data: 直接用）
function useThumb(it: LibItem): string {
  const [u, setU] = useState("");
  const path = it.src || it.thumb_url || "";
  useEffect(() => {
    if (!path) { setU(""); return; }
    if (path.startsWith("data:")) { setU(path); return; }
    let alive = true;
    contentFileUrl(path).then((x) => { if (alive) setU(x); }).catch(() => { if (alive) setU(""); });
    return () => { alive = false; };
  }, [path]);
  return u;
}
const durTxt = (s?: number | null) => { const v = Math.max(0, Math.round(Number(s || 0))); return `${Math.floor(v / 60)}:${String(v % 60).padStart(2, "0")}`; };
const Glyph = ({ k }: { k: string }) => (
  <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
    {k === "audio" ? <><path d="M9 18V6l11-2v12" /><circle cx="6.5" cy="18" r="2.5" /><circle cx="17.5" cy="16" r="2.5" /></>
      : k === "image" ? <><rect x="3.5" y="4.5" width="17" height="15" rx="2.5" /><circle cx="9" cy="10" r="1.6" /><path d="m20.5 16-4.5-4.5-8.5 8" /></>
        : <><rect x="3" y="5" width="13" height="14" rx="2.5" /><path d="m16 10 5-3v10l-5-3" /></>}
  </svg>
);

function Tile({ it, onOpen, i }: { it: LibItem; onOpen: () => void; i: number }) {
  useLang();
  const u = useThumb(it);
  const l = probeLine(it);
  const b = siftBadges(it.sift);
  return (
    <button type="button" className="qk-ml-tile qs-in" style={{ ["--i" as any]: Math.min(10, i) } as CSSProperties} onClick={onOpen}
      aria-label={`${it.label || ""} ${l.who} ${l.parts.join(" ")}`}>
      <span className={`pic${b.waste ? " waste" : ""}`}>{u ? <img src={u} alt="" /> : <span className="gl"><Glyph k={it.kind} /></span>}
        {/* 需要转码的只标「需要转码」（和内容里的格子同一说法），不再叠「需确认」 */}
        {it.kind === "transcode" ? <span className="cf">{t("需要转码")}</span> : l.warn && <span className="cf">{t("需确认")}</span>}
        {(b.waste || b.dup) && <span className="wf">{b.waste ? `${t("废片")} · ${b.waste}` : t("重复")}</span>}
        {(it.kind === "video" || it.kind === "audio" || it.kind === "transcode") && it.dur != null
          && <span className="du">{durTxt(it.dur)}{(it.sift?.shots || 0) > 1 ? ` · ${tf("{n} 段", { n: it.sift?.shots || 0 })}` : ""}</span>}</span>
      <span className="cap"><ProbeTag it={it} block /><small>{it.label || ""}</small><HitLine hits={it.hits} /></span>
    </button>
  );
}

// ── 素材库主视图 ────────────────────────────────────────────────────────────
export default function MediaLibrary({ demo, toast, accent, onBack }: { demo: boolean; toast: Toast; accent?: string; onBack: () => void }) {
  useLang();
  const [group, setGroup] = useState("date");
  const [flt, setFlt] = useState<Record<string, string>>({});
  const [pend, setPend] = useState(false);
  const [data, setData] = useState<LibResp | null>(null);
  const [err, setErr] = useState("");
  const [meta, setMeta] = useState<LibMeta | null>(demo ? DEMO_META : null);
  const [open, setOpen] = useState<LibItem | null>(null);
  const [gen, setGen] = useState(0);
  // 素材整理：废片 / 重复 / 有讲话 / 画面标签 + 搜索（画面·讲话）
  const [waste, setWaste] = useState(false);
  const [dup, setDup] = useState(false);
  const [speech, setSpeech] = useState(false);
  const [tag, setTag] = useState("");
  const [qIn, setQIn] = useState("");
  const [q, setQ] = useState("");
  const [qMode, setQMode] = useState("all");
  const [sheet, setSheet] = useState<{ it: LibItem; jump?: number | null } | null>(null);
  const [demoDups, setDemoDups] = useState<DupGroup[] | null>(null);
  const [photo, setPhoto] = useState(false);   // C10-2：拍照认商品 / 现场照片检查（浮层）
  useEffect(() => { const h = window.setTimeout(() => setQ(qIn.trim()), 350); return () => window.clearTimeout(h); }, [qIn]);

  useEffect(() => {
    if (demo || !hasBackend()) return;
    mediaLibraryApi.meta().then((m: any) => setMeta(m)).catch(() => { /* 取不到：点选面板里提示 */ });
  }, [demo]);
  useEffect(() => {
    const sx = { waste, dup, speech, tag, q, mode: qMode };
    if (demo || !hasBackend()) { setData(demoQuery(demoStore(), group, flt, pend, sx, demoDups)); return; }
    let alive = true;
    mediaLibraryApi.list({ group, ...flt, pending: pend || undefined, waste: waste || undefined, dup: dup || undefined,
      speech: speech || undefined, tag: tag || undefined, q: q || undefined, mode: q ? qMode : undefined })
      .then((r: any) => { if (alive) { setData(r); setErr(""); } })
      .catch((e: any) => { if (!alive) return; const s = Number(e?.status || 0); setErr(s === 404 || s === 405 ? "old" : "net"); setData((x) => x || null); });
    return () => { alive = false; };
  }, [demo, group, flt, pend, gen, waste, dup, speech, tag, q, qMode, demoDups]);
  // 还有在识别的：8 秒刷一次；只剩在整理的（镜头 / 画面 / 讲话·后台按资源慢慢做）：20 秒一次（离开这一页即停）
  useEffect(() => {
    if (demo || !(data?.pending || data?.sift?.pending)) return;
    const h = window.setTimeout(() => setGen((g) => g + 1), data?.pending ? 8000 : 20000);
    return () => window.clearTimeout(h);
  }, [demo, data]);

  const groups = useMemo(() => {
    const rows = data?.items || [];
    return (data?.groups || []).map((g) => ({ ...g, rows: rows.filter((x) => (x.keys[group] ?? "") === g.key) })).filter((g) => g.rows.length);
  }, [data, group]);
  const glabel = (axis: string, g: Facet): string => {
    if (axis === "date") return g.key ? dayLabel(toDate(`${g.key}T12:00:00`)) : t("拍摄日期未知");
    if (axis === "camera") return g.key ? g.label : t("未识别机型");
    if (axis === "draft") return g.label || t("未命名内容");
    if (axis === "orientation") return t(ORI[g.key] ?? "方向未知");
    if (axis === "color") return g.key ? td(g.label) : "—";
    if (axis === "fps") return g.key === "image" ? t("照片") : g.key === "audio" ? t("音频") : !g.key ? t("帧率未知")
      : `${g.key}fps${Number(g.key) >= HIGH_FPS ? t("（高帧率）") : ""}`;
    if (axis === "kind") return t(KIND[g.key] || g.key);
    return g.label;
  };
  const axisName = (a: string) => t((GROUPS.find(([k]) => k === a) || ["", a])[1] || a);
  const kinds = data?.facets?.kind || [];
  const total = data?.total ?? 0;
  const tags = data?.facets?.tag || [];
  const sc = data?.sift;
  const ai = data?.ai;
  const openMember = (m: DupMember) => {
    const it = (data?.items || []).find((x) => x.draft_id === m.draft_id && x.media_id === m.media_id);
    if (it) setSheet({ it });
  };

  if (err === "old") return <QsCard flat><div className="qs-note">{t("素材库需要系统升级到最新版本后使用")}</div></QsCard>;
  return (
    <>
      {/* 拍照认商品 / 现场照片检查（第 79 / 81 项的界面·结果永远不带价格） */}
      {photo && <QsModal onClose={() => setPhoto(false)} width={560} label={t("拍照识别")}
        top={<div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", marginBottom: 10 }}>
          <b style={{ fontSize: 15 }}>{t("拍照识别")}</b><QsX onClick={() => setPhoto(false)} /></div>}>
        <PhotoCheck demo={demo} accent={accent} />
      </QsModal>}
      <QsCard flat title={t("素材库")} sub={t("按拍摄日期、机型、项目自动整理 · 识别不准的点开改一次，同机型以后自动套用")}
        action={<span style={{ display: "inline-flex", gap: 14, flexWrap: "wrap" }}>
          <QsLink onClick={() => setPhoto(true)}>{t("拍照识别")}</QsLink>
          <QsLink onClick={onBack}>{t("← 返回内容列表")}</QsLink></span>}>
        <div className="qk-ml-bar">
          <SegSlide size="sm" value={group} options={GROUPS.map(([k, lb]): [string, string] => [k, t(lb)])} onChange={setGroup} label={t("分组")} accent={accent} />
          <span className="qk-ml-stat">{tf("共 {n} 个素材", { n: total })}{data?.pending ? ` · ${tf("{n} 个识别中", { n: data.pending })}` : ""}
            {data?.confirm ? ` · ${tf("{n} 个待确认", { n: data.confirm })}` : ""}
            {data?.sift?.pending ? ` · ${tf("{n} 个整理中", { n: data.sift.pending })}` : ""}</span>
        </div>
        <div className="qk-ml-search">
          <input className="qk-cc-in" value={qIn} onChange={(ev) => setQIn(ev.target.value.slice(0, 60))} maxLength={60}
            placeholder={qMode === "speech" ? t("搜索讲话内容，如：当天发货") : qMode === "visual" ? t("搜索画面内容，如：门店、产品特写") : t("搜索画面或讲话内容")}
            aria-label={t("搜索素材")} />
          <SegSlide size="sm" value={qMode} options={[["all", t("全部")], ["visual", t("画面")], ["speech", t("讲话")]]} onChange={setQMode} label={t("搜索范围")} accent={accent} />
        </div>
        {ai && ai.tier && ai.tier !== "full" && AI_REASON[ai.reason] && <div className="qk-ml-ai">{t(AI_REASON[ai.reason])}</div>}
        <div className="qk-ml-flt">
          {kinds.length > 1 && <>
            <button type="button" className={`qk-cc-chip${flt.kind === undefined ? " on" : ""}`} onClick={() => setFlt(({ kind: _k, ...x }) => x)}>{t("全部")}</button>
            {kinds.map((k) => <button key={k.key} type="button" className={`qk-cc-chip${flt.kind === k.key ? " on" : ""}`}
              onClick={() => setFlt((x) => ({ ...x, kind: k.key }))}>{glabel("kind", k)} {k.n}</button>)}
          </>}
          <button type="button" className={`qk-cc-chip${pend ? " on" : ""}`} onClick={() => setPend((v) => !v)}>{t("只看待确认")}</button>
          {sc && <>
            <button type="button" className={`qk-cc-chip${waste ? " on" : ""}`} onClick={() => setWaste((v) => !v)}>{t("废片")} {sc.waste}</button>
            <button type="button" className={`qk-cc-chip${dup ? " on" : ""}`} onClick={() => setDup((v) => !v)}>{t("重复")} {sc.dup_groups}</button>
            <button type="button" className={`qk-cc-chip${speech ? " on" : ""}`} onClick={() => setSpeech((v) => !v)}>{t("有讲话")} {sc.speech}</button>
          </>}
          {Object.entries(flt).filter(([k]) => k !== "kind").map(([k, v]) => (
            <button key={k} type="button" className="qk-cc-chip on" onClick={() => setFlt(({ [k]: _x, ...rest }) => rest)} aria-label={t("去掉这个筛选")}>
              {axisName(k)}{punct().c}{glabel(k, (data?.facets?.[k] || []).find((g) => g.key === v) || { key: v, label: v, n: 0 })} ×</button>
          ))}
        </div>
        {tags.length > 0 && <div className="qk-ml-flt qk-ml-tags"><span className="lb">{t("画面内容")}</span>
          {tags.slice(0, 12).map((g) => <button key={g.key} type="button" className={`qk-cc-chip${tag === g.key ? " on" : ""}`}
            onClick={() => setTag((x) => (x === g.key ? "" : g.key))}>{tagLabel(g.key)} {g.n}</button>)}
        </div>}
        {dup ? <DupGroups groups={data?.dup_groups || []} demo={demo} toast={toast} onOpen={openMember}
          onChanged={(g) => { if (g) setDemoDups(g); setGen((x) => x + 1); }} />
        : data == null ? [0, 1, 2].map((i) => <QsSkelRow key={i} i={i} />)
          : !groups.length ? <div className="qs-note" style={{ padding: "18px 0" }}>{err ? t("暂时取不到，稍后再看")
            : total ? t("这一类暂时没有素材") : t("还没有素材 · 在内容里上传照片、视频或音频后，会自动出现在这里")}</div>
            : groups.map((g) => (
              <section key={`${group}:${g.key}`} className="qk-ml-grp">
                <div className="qs-day flat qk-ml-hd"><b>{glabel(group, g)}</b><span>{tn(g.rows.length, "项")}</span>
                  {flt[group] === undefined && groups.length > 1 && <QsLink onClick={() => setFlt((x) => ({ ...x, [group]: g.key }))}>{t("只看这组")}</QsLink>}</div>
                <div className="qk-ml-grid">{g.rows.map((it, i) => <Tile key={`${it.draft_id}:${it.media_id}`} it={it} i={i}
                  onOpen={() => { const h = (it.hits || []).find((x) => x.type === "speech"); setSheet({ it, jump: h ? Number(h.t || 0) : null }); }} />)}</div>
              </section>
            ))}
        {data?.truncated && <div className="qs-note">{t("素材太多，只显示最近的一部分；可以按项目或日期筛选")}</div>}
        <div style={{ height: 6 }} />
      </QsCard>
      <PresetList demo={demo} toast={toast} gen={gen} onChanged={() => setGen((g) => g + 1)} />
      {sheet && <AssetSheet it={sheet.it} jump={sheet.jump} q={q} demo={demo} toast={toast} onClose={() => setSheet(null)}
        onChanged={() => setGen((g) => g + 1)} onProbe={() => { setOpen(sheet.it); setSheet(null); }} />}
      {open && <ProbeEditor draftId={open.draft_id} mediaId={open.media_id} demo={demo} demoItem={demo ? open : undefined} meta={meta} toast={toast}
        onClose={() => setOpen(null)} onSaved={() => setGen((g) => g + 1)} />}
    </>
  );
}

type SiftQ = { waste: boolean; dup: boolean; speech: boolean; tag: string; q: string; mode: string };
function demoQuery(all0: LibItem[], group: string, flt: Record<string, string>, pend: boolean, sx?: SiftQ, dups?: DupGroup[] | null): LibResp {
  const groupsDup = dups || demoDupGroups(all0);
  const extra = new Set(groupsDup.flatMap((g) => g.members.filter((m) => !m.keeper).map((m) => m.media_id)));
  const inDup = new Set(groupsDup.flatMap((g) => g.members.map((m) => m.media_id)));
  const all = all0.map((x) => ({ ...x, sift: x.sift ? { ...x.sift, dup: inDup.has(x.media_id) ? { groups: 1, extra: extra.has(x.media_id) ? 1 : 0, ids: [] } : null } : x.sift,
    hits: sx?.q ? demoQueryMatch(x, sx.q, sx.mode) : undefined }));
  const isW = (it: LibItem) => !!(it.sift && (it.sift.waste.length || it.sift.bad_shots));
  const ok = (it: LibItem, skip = "") => (!pend || it.state !== "ok" || !!(it.eff?.needs_confirm || []).length)
    && (!sx?.waste || isW(it)) && (!sx?.dup || !!it.sift?.dup) && (!sx?.speech || !!it.sift?.speech)
    && (!sx?.tag || skip === "tag" || (it.sift?.tags || []).includes(sx.tag)) && (!sx?.q || !!(it.hits || []).length)
    && Object.entries(flt).every(([k, v]) => k === skip || (it.keys[k] ?? "") === v);
  const items = all.filter((x) => ok(x)).sort((a, b) => String(b.date || "").localeCompare(String(a.date || "")));
  const facet = (axis: string, src: LibItem[]): Facet[] => {
    const m = new Map<string, Facet>();
    for (const it of src) {
      const k = it.keys[axis] ?? "";
      const lb = axis === "camera" ? [it.eff?.camera?.brand_label, it.eff?.camera?.model_label].filter(Boolean).join(" ")
        : axis === "draft" ? it.draft_title : axis === "color" ? String(it.eff?.color?.label || "") : k;
      const f = m.get(k) || { key: k, label: lb, n: 0 }; f.n += 1; m.set(k, f);
    }
    const arr = [...m.values()];
    return axis === "date" ? arr.sort((a, b) => (b.key || "").localeCompare(a.key || "")) : arr.sort((a, b) => b.n - a.n);
  };
  const facets: Record<string, Facet[]> = {};
  for (const a of ["date", "camera", "draft", "orientation", "color", "fps", "kind"]) facets[a] = facet(a, all.filter((x) => ok(x, a)));
  const tc: Record<string, number> = {};
  for (const x of all.filter((y) => ok(y, "tag"))) for (const k of x.sift?.tags || []) tc[k] = (tc[k] || 0) + 1;
  facets.tag = Object.keys(tc).sort((a, b) => tc[b] - tc[a]).map((k) => ({ key: k, label: k, n: tc[k] }));
  return { items, groups: facet(group, items), facets, total: all.length, pending: all.filter((x) => x.state === "pending").length,
    confirm: all.filter((x) => (x.eff?.needs_confirm || []).length).length, group,
    sift: { waste: all.filter(isW).length, dup_groups: groupsDup.length, speech: all.filter((x) => x.sift?.speech).length,
      pending: all.filter((x) => x.sift?.state === "pending").length },
    dup_groups: sx?.dup ? groupsDup : [], ai: { tier: "full", reason: "ok" } };
}

// ── 已记住的机型设置 ────────────────────────────────────────────────────────
function PresetList({ demo, toast, gen, onChanged }: { demo: boolean; toast: Toast; gen: number; onChanged: () => void }) {
  useLang();
  const [rows, setRows] = useState<Array<{ key: string; label: string; choice: Pick; set_by_name?: string; can_delete?: boolean }> | null>(null);
  useEffect(() => {
    if (demo || !hasBackend()) { setRows([{ key: "demo", label: "Sony FX3 · H.265 10bit 4:2:2 · 3840×2160 · 119.88fps", choice: { color: "slog3_sgamut3cine", speed: "slowmo" }, set_by_name: "Olivia Hayes", can_delete: true }]); return; }
    mediaLibraryApi.presets().then((r: any) => setRows(Array.isArray(r?.items) ? r.items : [])).catch(() => setRows([]));
  }, [demo, gen]);
  if (!rows || !rows.length) return null;
  const forget = async (key: string) => {
    if (demo) { setRows((x) => (x || []).filter((r) => r.key !== key)); toast(t("已忘掉这条记忆")); return; }
    try { await mediaLibraryApi.forgetPreset(key); toast(t("已忘掉这条记忆")); onChanged(); }
    catch (e: any) { toast(td(e?.detail || "") || t("没删掉，请稍后再试")); }
  };
  return (
    <QsCard flat title={t("已记住的机型设置")} sub={t("同机型、同样设置的新素材会自动套用这里的选择")}>
      {rows.map((r) => (
        <div key={r.key} className="qk-ml-pre">
          <div><b>{r.label}</b><small>{choiceText(r.choice)}{r.set_by_name ? ` · ${tf("{x} 记下的", { x: r.set_by_name })}` : ""}</small></div>
          {r.can_delete && <QsBtn sm onClick={() => forget(r.key)}>{t("忘掉")}</QsBtn>}
        </div>
      ))}
      <div style={{ height: 6 }} />
    </QsCard>
  );
}
function choiceText(c: Pick, meta: LibMeta = DEMO_META): string {
  const out: string[] = [];
  if (c.camera) out.push([meta.brands.find((b) => b.key === c.camera!.brand)?.label, c.camera.model].filter(Boolean).map((x) => td(String(x))).join(" "));
  if (c.color) out.push(td(meta.colors.find((x) => x.key === c.color)?.label || c.color));
  if (c.speed) out.push(td(meta.speeds.find((x) => x.key === c.speed)?.label || c.speed));
  if (c.lens != null) out.push(Number(c.lens) === 1 ? t("不是变形镜头") : `×${c.lens}`);
  return out.join(" · ");
}

// ── 单个素材：识别结果 + 手动点选（品牌→型号 / 色彩 / 帧率意图 / 镜头）────────────────────
export function ProbeEditor({ draftId, mediaId, demo, demoItem, meta, toast, onClose, onSaved }: {
  draftId: number; mediaId: string; demo: boolean; demoItem?: LibItem; meta: LibMeta | null; toast: Toast;
  onClose: () => void; onSaved: (it: LibItem) => void;
}) {
  useLang();
  const [det, setDet] = useState<Detail | null>(null);
  const [err, setErr] = useState("");
  const [sel, setSel] = useState<Pick>({});
  const [remember, setRemember] = useState(true);
  const [busy, setBusy] = useState(false);
  const [m, setM] = useState<LibMeta | null>(meta || (demo ? DEMO_META : null));
  useEffect(() => {
    if (demo || !hasBackend()) {
      const it = demoItem || demoStore().find((x) => x.draft_id === draftId && x.media_id === mediaId);
      if (it) { const d = demoDetail(it); setDet(d); setSel(d.choice); } else setErr(t("素材不存在"));
      return;
    }
    let alive = true;
    mediaLibraryApi.probe(draftId, mediaId).then((r: any) => { if (alive) { setDet(r); setSel(r?.choice || {}); } })
      .catch((e: any) => { if (alive) setErr(td(e?.detail || "") || t("暂时取不到，稍后再看")); });
    if (!m) mediaLibraryApi.meta().then((x: any) => { if (alive) setM(x); }).catch(() => { /* ignore */ });
    return () => { alive = false; };
  }, [draftId, mediaId, demo]);   // eslint-disable-line react-hooks/exhaustive-deps

  const it = det?.item;
  const p = det?.probe || null;
  const canPreset = det?.can_set_preset !== false;   // 员工：勾选框置灰 +「由老板或经理设置」·提交一律不记
  const e = it?.eff || {};
  // 需要转码的视频：ffprobe 读得出元数据的照样能点色彩/帧率/镜头；只读出部分结论（partial）的只能改机型
  const isVideo = it?.kind === "video" || (it?.kind === "transcode" && p?.kind === "video" && !p?.partial);
  const brand = sel.camera?.brand || e.camera?.brand || "";
  const colors = (m?.colors || []).filter((c) => !(c.brands || []).length || (c.brands || []).includes(brand));
  const models = (m?.brands || []).find((b) => b.key === sel.camera?.brand)?.models || [];
  const ruleTxt = (d?: Det) => (d?.rule ? [td(m?.rules?.[d.rule] || ""), d.evidence || ""].filter(Boolean).join(" · ") : "");
  const now = (axis: "camera" | "color" | "speed" | "lens") => {
    const d: any = (e as any)[axis] || {};
    const v = axis === "camera" ? ([d.brand_label ? td(String(d.brand_label)) : "", (d as any).model_label || (d as any).model || ""].filter(Boolean).join(" ") || t("未识别机型"))
      : axis === "color" ? td(String(d.label || "")) : axis === "speed" ? td(m?.speeds.find((x) => x.key === d.value)?.label || String(d.value || ""))
        : Number(d.value || 1) === 1 ? t("不是变形镜头") : `×${d.value}`;
    const P = punct();
    return `${v}${P.o}${t(SRC[d.source || "auto"] || "自动识别")}${d.conf && (d.source || "auto") === "auto" ? ` · ${t(CONF[d.conf] || d.conf)}` : ""}${P.e}`;
  };
  const need = new Set(e.needs_confirm || []);
  const chip = (on: boolean, label: string, onClick: () => void, k?: string) => (
    <button key={k ?? label} type="button" className={`qk-cc-chip${on ? " on" : ""}`} onClick={onClick}>{label}</button>
  );
  const setAxis = (axis: keyof Pick, v: any) => setSel((x) => { const n = { ...x }; if (v === undefined) delete n[axis]; else (n as any)[axis] = v; return n; });
  const save = async (resetAll = false) => {
    if (!det || !it) return;
    const body: Record<string, any> = { remember: canPreset && remember };
    for (const a of ["camera", "color", "speed", "lens"] as const) {
      const had = (det.choice as any)?.[a] !== undefined;
      const want = resetAll ? undefined : (sel as any)[a];
      if (want !== undefined) body[a] = want; else if (had) body[a] = "auto";
    }
    if (Object.keys(body).length === 1) { onClose(); return; }
    if (demo || !hasBackend()) {   // 演示：只改本页的演示素材（素材库与内容里的格子同一份）
      const nx = demoApply(it, resetAll ? {} : sel);
      _demoStore = demoStore().map((x) => (x.draft_id === nx.draft_id && x.media_id === nx.media_id ? nx : x));
      onSaved(nx); toast(t("演示模式 · 已在本页记住")); onClose(); return;
    }
    setBusy(true);
    try {
      const r: any = await mediaLibraryApi.setProbe(draftId, mediaId, body as MediaProbeChoiceBody);
      toast(t("已保存")); if (r?.item) onSaved(r.item); onClose();
    } catch (ex: any) { toast(td(ex?.detail || "") || t("没保存上，请稍后再试")); } finally { setBusy(false); }
  };
  const v = p?.video || null;
  const facts: Array<[string, string]> = [];
  if (p) {
    facts.push([t("文件"), [it?.label, p.container?.label].filter(Boolean).join(" · ")]);
    if (v) {
      facts.push([t("编码"), [v.codec_label, v.profile, v.bit_depth ? `${v.bit_depth}bit` : "", v.chroma].filter(Boolean).join(" · ")]);
      facts.push([t("画面"), [`${v.display_width}×${v.display_height}`, v.sar && v.sar !== "1:1" ? `SAR ${v.sar}` : "", t(ORI[String(e.orientation?.value || "")] || "")].filter(Boolean).join(" · ")]);
      facts.push([t("帧率"), [v.fps?.label ? `${v.fps.label}fps` : "", v.vfr ? t("可变帧率") : ""].filter(Boolean).join(" · ")]);
      facts.push([t("色彩标记"), [v.color?.primaries, v.color?.transfer, v.color?.matrix].filter(Boolean).join(" / ") || t("没有标记")]);
    }
    if (p.photo) facts.push([t("拍摄参数"), [p.photo.exposure ? `${p.photo.exposure}s` : "", p.photo.f_number ? `f/${p.photo.f_number}` : "", p.photo.iso ? `ISO ${p.photo.iso}` : "", p.photo.focal_mm ? `${p.photo.focal_mm}mm` : "", p.photo.lens || ""].filter(Boolean).join(" · ") || "—"]);
    for (const a of p.audio || []) facts.push([t("音频"), [a.codec_label ? td(a.codec_label) : "", a.sample_rate ? `${a.sample_rate / 1000}kHz` : "", a.channels ? tf("{n} 声道", { n: a.channels }) : ""].filter(Boolean).join(" · ")]);
    if (it?.transcode) facts.push([t("需要转码"), it.transcode]);
    if (p.timecode || e.timecode?.value || v?.timecode) facts.push([t("时间码"), String(e.timecode?.value || v?.timecode || p.timecode)]);
    if (p.shot?.date) facts.push([t("拍摄日期"), p.shot.date]);
    if (p.place) facts.push([t("地点（约 1 公里）"), `${p.place.lat}, ${p.place.lon}`]);
  }
  const axisRow = (axis: "camera" | "color" | "speed" | "lens", title: string, body: any) => (
    <div className={`qk-ml-ax${need.has(axis) ? " need" : ""}`}>
      <div className="hd"><b>{title}</b><span>{t("现在")}{punct().c}{now(axis)}</span>{need.has(axis) && <em>{t("需确认")}</em>}</div>
      {ruleTxt((p?.detect || {})[axis]) && <div className="why">{t("依据")}{punct().c}{ruleTxt((p?.detect || {})[axis])}</div>}
      <div className="chips">{body}</div>
    </div>
  );
  return (
    <QsModal onClose={onClose} width={720} label={t("素材识别")}>
      <div className="qk-ml-ed">
        <div className="qk-ml-ed-hd">
          {it && <span className="pv"><EdThumb it={it} /></span>}
          <div style={{ minWidth: 0, flex: 1 }}>
            <div className="tt">{it?.label || t("素材")}</div>
            {it && <div className="sub">{it.draft_title || t("未命名内容")}</div>}
            {it && <div style={{ marginTop: 6 }}><ProbeTag it={it} block /></div>}
          </div>
          <QsX onClick={onClose} />
        </div>
        {err ? <div className="qs-note">{err}</div> : !det ? [0, 1, 2].map((i) => <QsSkelRow key={i} i={i} />) : (<>
          {it?.state === "pending" && <div className="qs-note">{t("素材还在识别中，请稍后再看")}</div>}
          {!!facts.length && <dl className="qk-ml-facts">{facts.map(([k, val]) => <div key={k}><dt>{k}</dt><dd>{val}</dd></div>)}</dl>}
          {it && <ProxyRow it={it} demo={demo} />}
          <div className="qk-ml-sec">{t("识别不准？手动选一下")}</div>
          {axisRow("camera", t("机型"), <>
            {chip(!sel.camera, t("自动识别"), () => setAxis("camera", undefined), "_auto")}
            {(m?.brands || []).map((b) => chip(sel.camera?.brand === b.key, td(b.label), () => setAxis("camera", { brand: b.key, model: sel.camera?.brand === b.key ? sel.camera.model : "" }), b.key))}
            {sel.camera && <div className="models">
              {models.map((md) => chip(sel.camera?.model === md, md, () => setAxis("camera", { brand: sel.camera!.brand, model: md }), md))}
              <input className="qk-cc-in" style={{ maxWidth: 220, padding: "5px 10px" }} placeholder={t("其他型号（可手填）")} value={models.includes(sel.camera.model) ? "" : sel.camera.model}
                onChange={(ev) => setAxis("camera", { brand: sel.camera!.brand, model: ev.target.value.slice(0, 60) })} />
            </div>}
          </>)}
          {isVideo && axisRow("color", t("色彩"), <>
            {chip(!sel.color, t("自动识别"), () => setAxis("color", undefined), "_auto")}
            {colors.map((c) => chip(sel.color === c.key, td(c.label), () => setAxis("color", c.key), c.key))}
          </>)}
          {isVideo && axisRow("speed", t("帧率意图"), <>
            {chip(!sel.speed, t("自动识别"), () => setAxis("speed", undefined), "_auto")}
            {(m?.speeds || []).map((s) => chip(sel.speed === s.key, td(s.label), () => setAxis("speed", s.key), s.key))}
          </>)}
          {isVideo && axisRow("lens", t("镜头"), <>
            {chip(sel.lens == null, t("自动识别"), () => setAxis("lens", undefined), "_auto")}
            {(m?.lenses || []).map((l) => chip(sel.lens != null && Math.abs(Number(sel.lens) - l.value) < 0.006, l.value === 1 ? t("不是变形镜头") : l.label, () => setAxis("lens", l.value), String(l.value)))}
          </>)}
          {it?.can_remember && (
            <label className={`qk-ml-rem${canPreset ? "" : " off"}`}>
              <input type="checkbox" checked={canPreset && remember} disabled={!canPreset} onChange={(ev) => setRemember(ev.target.checked)} />
              <span>{t("同机型同设置的素材以后自动套用")}<small>{canPreset ? det.settings_label : t("由老板或经理设置")}</small></span>
            </label>
          )}
          {det.preset && <div className="qs-note">{tf("这类素材已按「{x}」记住", { x: choiceText(det.preset.choice, m || DEMO_META) })}{det.preset.set_by_name ? ` · ${tf("{x} 记下的", { x: det.preset.set_by_name })}` : ""}</div>}
          <div className="qs-note">{t("写在相机私有数据里的设置（如 S-Log、V-Log、S&Q 慢动作）能读到的会自动识别，读不到的（如 D-Log、N-Log）需要手动选一次。手动选择不会改动内容本身，只影响之后怎么成片。")}</div>
          <div className="qk-ml-act">
            <QsBtn onClick={() => save(true)} disabled={busy}>{t("全部恢复自动识别")}</QsBtn>
            <QsBtn kind="pri" onClick={() => save(false)} disabled={busy}>{busy ? t("保存中…") : t("保存")}</QsBtn>
          </div>
        </>)}
      </div>
    </QsModal>
  );
}
// 代理文件：状态一行 + 生成好了可以在这里播放（带鉴权取成 blob·点了才取·成片仍用原片）
function ProxyRow({ it, demo }: { it: LibItem; demo: boolean }) {
  useLang();
  const [src, setSrc] = useState("");
  const [busy, setBusy] = useState(false);
  const px = it.proxy;
  if (!px || px.state === "none") return null;
  const play = async () => {
    if (demo || !hasBackend() || !px.url) return;
    setBusy(true);
    try { setSrc(await contentFileUrl(px.url)); } catch { /* 取不到：按钮还在，可再点 */ } finally { setBusy(false); }
  };
  return (
    <div className={`qk-ml-proxy${px.state === "ready" ? " ok" : ""}`}>
      <div className="hd"><b>{t("代理文件")}</b><span>{td(px.label)}</span>
        {px.state === "ready" && !src && !demo && <button type="button" className="qk-cc-chip" onClick={play} disabled={busy}>{busy ? t("加载中…") : t("播放")}</button>}</div>
      {src && <video src={src} controls playsInline preload="metadata" />}
    </div>
  );
}
function EdThumb({ it }: { it: LibItem }) {
  const u = useThumb(it);
  return u ? <img src={u} alt="" /> : <span className="gl"><Glyph k={it.kind} /></span>;
}

// ── 草稿素材格子上的识别小标签（内容中心 MediaCard 用）──────────────────────────────
export function useDraftProbes(draftId: number | null | undefined, sig: string, demo: boolean): Record<string, LibItem> {
  const [map, setMap] = useState<Record<string, LibItem>>({});
  const [tick, setTick] = useState(0);
  useEffect(() => {
    if (!draftId) { setMap({}); return; }
    if (demo || !hasBackend()) {
      setMap(Object.fromEntries(demoStore().filter((x) => x.draft_id === draftId).map((x) => [x.media_id, x])));
      return;
    }
    let alive = true;
    mediaLibraryApi.list({ draft_id: draftId, group: "date" }).then((r: any) => {
      if (!alive) return;
      setMap(Object.fromEntries((r?.items || []).map((x: LibItem) => [x.media_id, x])));
      if (r?.pending) window.setTimeout(() => { if (alive) setTick((v) => v + 1); }, 8000);
    }).catch(() => { if (alive) setMap({}); });
    return () => { alive = false; };
  }, [draftId, sig, demo, tick]);
  return map;
}
export function DraftProbeChip({ it, onOpen }: { it: LibItem; onOpen: () => void }) {
  useLang();
  const l = probeLine(it);
  // 格子只有一百来像素宽：只放「型号 · Log/HDR」这么短的一截（完整一行在悬停提示与点开的面板里）；要确认的只写「需确认」
  const cam = it.eff?.camera || {};
  const col = it.eff?.color;
  const short = [cam.model_label || cam.model || (cam.brand_label ? td(cam.brand_label) : ""),
    col?.value && col.value !== "sdr" && col.value !== "unknown" ? shortColor(col) : ""].filter(Boolean).join(" · ") || l.parts[0] || "";
  return (
    <button type="button" className={`qk-ml-chip${l.warn ? " warn" : ""}`} aria-label={`${[l.who, ...l.parts].filter(Boolean).join(" · ")}${l.act ? ` → ${l.act}` : ""}`}
      onClick={(ev) => { ev.stopPropagation(); onOpen(); }} onMouseDown={(ev) => ev.stopPropagation()} draggable={false}>
      {l.warn ? t("需确认") : short}{!l.warn && l.act ? " →" : ""}
    </button>
  );
}
