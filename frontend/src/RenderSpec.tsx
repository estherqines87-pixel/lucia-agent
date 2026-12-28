// 内容中心「成片」卡的输出规格。普通人一眼能懂：画幅两种入口（按平台 / 按原片）+ 一行规格摘要 + 「每个平台拿到哪一版」；
// 专业项（分辨率 / 帧率 / 编码 / 位深 /HDR / 码率 / 出片方式 / 变形 / 慢动作 / LUT）收在「高级设置」里。取值与选路只来
// 自后端导出的 videoPresets.gen.ts + videoPlan.ts（真实环境再以 /api/content/meta 的 video_presets 为准·同一份）。
import { useRef, useState } from "react";
import { contentUploadLut } from "./api";
import { getLang, t, tf, useLang } from "./i18n";
import SegSlide from "./SegSlide";
import { VIDEO_PRESETS } from "./videoPresets.gen";
import { type VpNote, type VpPlan, type VpSpec, VP_MASTER_KEY, vpFpsLabel, vpFpsWindow, vpFrameSize, vpParseFps, vpPlan, vpRatio } from "./videoPlan";
import "./renderspec.css";

const P: any = VIDEO_PRESETS;
const ASPECT_KEYS: string[] = P.aspects.map((a: any) => a.key);
const HINT_ZH: Record<string, string> = Object.fromEntries(P.aspects.map((a: any) => [a.key, a.hint]));
const FPS_KEYS: string[] = P.fps.map((f: any) => f.key);
// 帧率分组：组与组内顺序来自后端 FPS_GROUPS；组名在这里（三语词典）
const FPS_GROUPS: Array<{ key: string; keys: string[] }> = P.fps_groups;
const FPS_GROUP_LABEL: Record<string, () => string> = {
  common: () => t("常用"), cine: () => t("电影与广播"), hfr: () => t("高帧率"), low: () => t("低帧率"),
};
const isFpsChoice = (v: string) => v === "auto" || v === "source" || FPS_KEYS.includes(v);
const RES_KEYS: string[] = P.res.map((r: any) => r.key);
const RES_SHORT: Record<string, number> = Object.fromEntries(P.res.map((r: any) => [r.key, r.short]));
const ANAMORPHIC: number[] = P.anamorphic;
const PLAT_ZH: Record<string, string> = { douyin: "抖音", xiaohongshu: "小红书", facebook: "Facebook", instagram: "Instagram",
  threads: "Threads", tiktok: "TikTok", wechat_mp: "微信公众号", moments: "朋友圈", youtube: "YouTube", wechat_channels: "视频号",
  bilibili: "B站", kuaishou: "快手", wecom_moments: "企业微信客户朋友圈", _default: "通用", [VP_MASTER_KEY]: "成片原版" };

export type OutForm = {
  mode: "platform" | "source"; aspect: string; fit: string; matte: string; res: string; fps: string; fps_custom: boolean; fps_text: string;
  codec: string; bit_depth: number;
  hdr: string; rate: string; quality: string; mbps: string; max_mbps: string; outputs: string; anamorphic: number; conform: string;
  lut: { name: string; label: string } | null; lut_scope: string;
};
export type SourceHints = { log?: string[]; hdr?: string[]; hfr?: string[]; anamorphic?: string[]; vfr?: string[];
  // 后半（旧后端没有这几项 = 按以前的提示）：会自动还原 / 要用户 LUT / 自动识别是 Log 但要确认 / 疑似 Log
  log_auto?: string[]; log_need_lut?: string[]; log_confirm?: string[]; log_suspect?: string[] };
// 视频引擎（/api/content/meta 的 render_engine）：增强版且探测到 Log 自动还原能力时才说「会自动还原」
export type RenderEngineInfo = { engine?: string; key?: string; label?: string; pro?: Array<{ key: string; label: string }> };
export type EncoderInfo = { family?: string; label?: string; hw?: boolean; gpu?: string; chip?: string; nv_422?: string; notes?: string[] };

/** 存库规格 → 界面状态（没设过的取默认值）。 */
export function outFromSpec(spec: any): OutForm {
  const s = spec || {};
  const rate = s.rate && typeof s.rate === "object" ? s.rate : {};
  const src = s.frame_mode === "source";
  const fps = s.fps === undefined || s.fps === null || s.fps === "" ? "auto" : String(s.fps);
  const custom = !isFpsChoice(fps);         // 存的是自定义帧率（18、18000/1001）：下拉停在「自定义」、输入框里是它
  return {
    mode: src ? "source" : "platform", aspect: !src && ASPECT_KEYS.includes(String(s.aspect)) ? String(s.aspect) : "9:16",
    fit: src ? String(s.source_fit || "original") : "original", matte: String(s.matte_in || "16:9"),
    res: RES_KEYS.includes(String(s.res)) ? String(s.res) : P.default_res,
    fps, fps_custom: custom, fps_text: custom ? vpFpsLabel(fps) : "",
    codec: s.codec === "hevc" ? "hevc" : "h264", bit_depth: Number(s.bit_depth) === 10 ? 10 : 8, hdr: ["hlg", "pq"].includes(s.hdr) ? s.hdr : "sdr",
    rate: ["quality", "bitrate"].includes(rate.mode) ? rate.mode : "auto", quality: ["standard", "high", "max"].includes(rate.quality) ? rate.quality : "high",
    mbps: rate.mbps ? String(rate.mbps) : "", max_mbps: rate.max_mbps ? String(rate.max_mbps) : "",
    outputs: s.outputs === "single" ? "single" : "per_platform", anamorphic: Number(s.anamorphic) || 1,
    conform: ["off", "all"].includes(s.conform) ? s.conform : "auto",
    lut: s.lut && typeof s.lut === "object" && s.lut.name ? { name: String(s.lut.name), label: String(s.lut.label || "") } : null,
    lut_scope: s.lut_scope === "all" ? "all" : "log",
  };
}

/** 界面状态 → 成片请求体（RenderBody 的输出相关键·后端只存跟默认值不同的项）。 */
export function outToBody(o: OutForm): Record<string, any> {
  const fpsNum = /^\d+$/.test(o.fps) ? Number(o.fps) : o.fps;
  const rate: Record<string, any> = { mode: o.rate };
  if (o.rate === "quality") rate.quality = o.quality;
  if (o.rate === "bitrate") rate.mbps = Number(o.mbps) || undefined;
  if (o.rate !== "auto" && o.max_mbps.trim()) rate.max_mbps = Number(o.max_mbps);
  return {
    aspect: o.mode === "source" ? "source" : o.aspect, frame_mode: o.mode, source_fit: o.fit, matte_in: o.matte, res: o.res,
    fps: fpsNum, codec: o.codec, bit_depth: o.bit_depth, hdr: o.hdr, rate, outputs: o.outputs, anamorphic: o.anamorphic,
    conform: o.conform, lut: o.lut ? { name: o.lut.name, label: o.lut.label } : null, lut_scope: o.lut_scope,
  };
}

/** 界面状态 → 选路用的规格（与后端 normalize 后的形状一致）。 */
function outToSpec(o: OutForm): VpSpec {
  const aspect = o.mode === "source" ? (o.fit === "scope_matte" || o.fit === "scope_crop" ? "2.39:1" : "source") : o.aspect;
  const hdr = o.hdr;
  const bd = hdr !== "sdr" ? 10 : o.bit_depth;
  const codec = bd === 10 ? "hevc" : o.codec;
  const rate = o.rate === "auto" ? null : {
    mode: o.rate, ...(o.rate === "quality" ? { quality: o.quality } : {}), ...(o.rate === "bitrate" ? { mbps: Number(o.mbps) || undefined } : {}),
    ...(o.max_mbps.trim() ? { max_mbps: Number(o.max_mbps) } : {}),
  };
  return { aspect, fps: /^\d+$/.test(o.fps) ? Number(o.fps) : o.fps, res: o.res, codec, bit_depth: bd, hdr, rate, outputs: o.outputs };
}

const resLabel = (k: string) => ({ "720p": "720p", "1080p": "1080p", "1440p": t("1440p（2K）"), "2160p": t("2160p（4K）") } as Record<string, string>)[k] || k;
const fpsLabel = (k: string) => (k === "auto" ? t("自动（跟原片同制式）") : k === "source" ? t("跟随原片") : tf("{n} 帧", { n: vpFpsLabel(k) }));
const platLabel = (p: string) => t(PLAT_ZH[p] || p);
/** 自定义帧率输入框的校验结果（与后端同规则·空着不算错）。 */
const fpsCheck = (text: string) => (text.trim() ? vpParseFps(text.trim()) : null);
const codecLabel = (c: string, bd: number, hdr: string) =>
  `${c === "hevc" ? "HEVC" : "H.264"} ${bd}bit${hdr === "hlg" ? " · HDR HLG" : hdr === "pq" ? " · HDR PQ" : ""}`;

/** 一路输出的人话：1080×1920 · H.264 8bit · 峰值 ≤12 Mbps。 */
function encLine(o: OutForm, e: VpPlan["encodes"][number]): string {
  const parts: string[] = [];
  const r = o.mode === "source" ? (o.fit === "scope_crop" || o.fit === "scope_matte" ? vpRatio("2.39:1") : null) : vpRatio(o.aspect);
  if (o.mode === "source" && o.fit === "scope_matte") {
    const [w, h] = vpFrameSize(o.matte === "9:16" ? 9 / 16 : 16 / 9, e.short_side);
    parts.push(`${w}×${h}`);
  } else if (r) {
    const [w, h] = vpFrameSize(r, e.short_side);
    parts.push(`${w}×${h}`);
  } else parts.push(tf("跟随原片 · {x} 档", { x: resLabel(Object.keys(RES_SHORT).find((k) => RES_SHORT[k] === e.short_side) || "") }));
  if (e.fps) parts.push(tf("{n} 帧", { n: vpFpsLabel(e.fps) }));
  parts.push(codecLabel(e.codec, e.bit_depth, e.hdr));
  parts.push(e.rate.mode === "vbr" ? tf("平均 {n} Mbps", { n: e.rate.target_mbps }) : tf("峰值 ≤{n} Mbps", { n: e.rate.max_mbps }));
  return parts.join(" · ");
}

/** 所选帧率的数值（自动 / 跟随原片 / 填错 = null）。 */
function fpsNum(key: string): number | null {
  const r = vpParseFps(key);
  if (!r.key) return null;
  const f = P.fps.find((x: any) => x.key === r.key);
  return f ? f.num / f.den : r.key.includes("/") ? Number(r.key.split("/")[0]) / 1001 : Number(r.key);
}

function noteText(n: VpNote, chosen: string): string {
  const p = platLabel(n.platform);
  switch (n.kind) {
    case "max_res": return tf("{p}：最高 {x}，这一版按 {x} 出", { p, x: String(n.value) });
    case "h264_only": return tf("{p}：只收 H.264，这一版按 H.264 出", { p });
    case "no_hdr": return tf("{p}：不收 HDR，这一版自动转成 SDR", { p });
    case "cap": return tf("{p}：官方码率上限 {n} Mbps，这一版封顶 {n} Mbps", { p, n: String(n.value) });
    case "fps_cap": case "fps_up": {   // 只改这个平台这一版：整除降帧（每 k 帧留 1 帧）/ 每帧重复 k 次
      const [lo, hi] = vpFpsWindow(n.platform);
      const x = vpFpsLabel(String(n.value)), a = fpsNum(chosen), b = fpsNum(String(n.value));
      const k = a && b ? (n.kind === "fps_cap" ? a / b : b / a) : 0;
      const whole = k >= 2 && Math.abs(k - Math.round(k)) < 1e-6;
      if (n.kind === "fps_cap") return whole ? tf("{p}：最高 {n} 帧，这一版自动降到 {x} 帧（每 {k} 帧留 1 帧，不插帧）", { p, n: hi, x, k: Math.round(k) })
        : tf("{p}：最高 {n} 帧，这一版自动换算成 {x} 帧", { p, n: hi, x });
      return whole ? tf("{p}：最低 {n} 帧，这一版按 {x} 帧出（每帧重复 {k} 次，画面不变）", { p, n: lo, x, k: Math.round(k) })
        : tf("{p}：最低 {n} 帧，这一版自动换算成 {x} 帧", { p, n: lo, x });
    }
    case "fps_play": { const pl = (P.platforms[n.platform] || {}).fps_play || [1440, 30];
      return tf("{p}：{x} 以下最高按 {n} 帧播放，想按高帧率播放请把分辨率选到 {x} 或以上", { p, x: String(n.value), n: pl[1] }); }
    case "h264_l6": return tf("{p}：4K 超过 60 帧的 H.264 要用 Level 6，不少手机和电视解不了，建议改选 HEVC", { p });
    default: return "";
  }
}

const ShapeIco = ({ k }: { k: string }) => {
  const r = vpRatio(k) || 1;
  const w = r >= 1 ? 14 : Math.max(5, 14 * r), h = r >= 1 ? Math.max(5, 14 / r) : 14;
  return <svg viewBox="0 0 16 16" aria-hidden="true"><rect x={(16 - w) / 2} y={(16 - h) / 2} width={w} height={h} rx="1.6" fill="none" stroke="currentColor" strokeWidth="1.5" /></svg>;
};

export function RenderSpecPanel({ o, setO, channels, hints, encoder, engine, logLook, demo, draftId, canEdit, toast, accent }: {
  o: OutForm; setO: (f: (x: OutForm) => OutForm) => void; channels: string[]; hints?: SourceHints | null; encoder?: EncoderInfo | null;
  engine?: RenderEngineInfo | null; logLook?: string;
  demo: boolean; draftId?: number | null; canEdit: boolean; toast: (m: string) => void; accent?: string;
}) {
  useLang();
  const [adv, setAdv] = useState(false);
  const [lutBusy, setLutBusy] = useState(false);
  const fileRef = useRef<HTMLInputElement>(null);
  const set = (p: Partial<OutForm>) => setO((x) => ({ ...x, ...p }));
  const plan = vpPlan(outToSpec(o), channels);
  const nLog = hints?.log?.length || 0, nHdr = hints?.hdr?.length || 0, nHfr = hints?.hfr?.length || 0, nAna = hints?.anamorphic?.length || 0;
  // Log 自动还原 v2：新后端按四种状态细分；旧后端只有 log → 照以前一句话
  const v2 = Array.isArray(hints?.log_auto);
  const nAuto = hints?.log_auto?.length || 0, nLut = hints?.log_need_lut?.length || 0;
  const nAsk = (hints?.log_confirm?.length || 0) + (hints?.log_suspect?.length || 0);
  const canRestore = engine?.engine === "render" && !!(engine?.pro || []).some((x) => x.key === "log_restore");
  const nGray = v2 ? (canRestore ? 0 : nAuto) : nLog;    // 不还原会发灰、只能靠 LUT 的（引擎不在 / 旧后端）
  const dis = !canEdit;

  const pickLut = () => {
    if (demo) { toast(t("演示模式 · 连接后端后可上传")); return; }
    if (!draftId) { toast(t("先保存草稿，再上传 LUT")); return; }
    fileRef.current?.click();
  };
  const onLut = async (f: File | undefined) => {
    if (!f || !draftId) return;
    setLutBusy(true);
    try {
      const r: any = await contentUploadLut(draftId, f);
      if (r?.lut?.name) { set({ lut: { name: r.lut.name, label: r.lut.label || f.name } }); toast(t("LUT 已上传，重新生成视频后生效")); }
    } catch (e: any) { toast(e?.detail ? t(String(e.detail)) : t("LUT 没传上，请稍后再试")); } finally { setLutBusy(false); if (fileRef.current) fileRef.current.value = ""; }
  };

  const summary = [resLabel(o.res), fpsLabel(o.fps), codecLabel(o.bit_depth === 10 || o.hdr !== "sdr" ? "hevc" : o.codec, o.hdr !== "sdr" ? 10 : o.bit_depth, o.hdr),
    o.rate === "auto" ? t("码率自动") : o.rate === "quality" ? t("画质优先") : tf("{n} Mbps", { n: o.mbps || "-" }),
    channels.length > 1 ? (o.outputs === "single" ? t("出一版兼容") : t("各平台各出一版")) : ""].filter(Boolean).join(" · ");

  return (
    <div className="qk-rs">
      <div className="qk-cc-field"><span className="qk-cc-lb">{t("画幅")}</span>
        <div><SegSlide size="sm" value={o.mode} label={t("画幅")} accent={accent} onChange={(k) => !dis && set({ mode: k })}
          options={[["platform", t("按平台")], ["source", t("按原片")]]} /></div>
        {o.mode === "platform" ? (
          <>
            <div className="qk-rs-chips" role="radiogroup" aria-label={t("画面比例")}>
              {ASPECT_KEYS.map((k) => (
                <button key={k} type="button" role="radio" aria-checked={o.aspect === k} disabled={dis}
                  className={`qk-cc-chip${o.aspect === k ? " on" : ""}`} onClick={() => set({ aspect: k })}><ShapeIco k={k} />{k}</button>
              ))}
            </div>
            <span className="qk-cc-note">{t(HINT_ZH[o.aspect] || "")}</span>
          </>
        ) : (
          <>
            <div className="qk-rs-chips" role="radiogroup" aria-label={t("按原片")}>
              {([["original", t("原比例")], ["desqueeze", t("去挤压后")], ["scope_matte", t("2.39:1 加黑边")], ["scope_crop", t("2.39:1 裁切")]] as Array<[string, string]>).map(([k, lb]) => (
                <button key={k} type="button" role="radio" aria-checked={o.fit === k} disabled={dis}
                  className={`qk-cc-chip${o.fit === k ? " on" : ""}`} onClick={() => set({ fit: k })}>{lb}</button>
              ))}
            </div>
            <span className="qk-cc-note">{o.fit === "original" ? t("跟第一段视频的画面比例一样（没有视频时跟第一张图）")
              : o.fit === "desqueeze" ? t("变形镜头拍的素材按下面的倍率拉宽还原，成片比例 = 原比例 × 倍率")
                : o.fit === "scope_matte" ? t("画面裁成 2.39:1 宽银幕，上下加黑边放进外框") : t("直接出 2.39:1 宽银幕成片")}</span>
            {o.fit === "scope_matte" && (
              <div><SegSlide size="sm" value={o.matte} label={t("外框")} accent={accent} onChange={(k) => !dis && set({ matte: k })}
                options={[["16:9", t("16:9 外框")], ["9:16", t("9:16 外框")]]} /></div>
            )}
            {(o.fit === "desqueeze" || o.anamorphic > 1) && (
              <label className="qk-rs-row"><span>{t("变形镜头倍率")}</span>
                <select className="qk-cc-in" value={String(o.anamorphic)} disabled={dis} onChange={(e) => set({ anamorphic: Number(e.target.value) })}>
                  {ANAMORPHIC.map((x) => <option key={x} value={String(x)}>{x === 1 ? t("不是变形镜头") : `${x}x`}</option>)}
                </select></label>
            )}
          </>
        )}
      </div>

      {(nLog > 0 || nAsk > 0 || nHdr > 0 || nHfr > 0 || nAna > 0) && (
        <div className="qk-rs-hints">
          {nGray > 0 && (
            <div className="qk-cc-hit amber"><b>{tf("检测到 {n} 段疑似 Log 素材，不还原的话成片会发灰", { n: nGray })}</b>
              <span className="det">{t("可以上传你相机厂商提供的 .cube LUT 来还原颜色（我们不内置厂商 LUT）。")}</span>
              {canEdit && <div style={{ marginTop: 6 }}><button type="button" className="qk-cc-chip" onClick={pickLut} disabled={lutBusy}>{lutBusy ? t("上传中…") : o.lut ? t("换一个 LUT") : t("上传 LUT（.cube）")}</button></div>}
            </div>
          )}
          {v2 && canRestore && nAuto > 0 && (
            <div className="qk-cc-hit"><b>{tf("{n} 段 Log 素材成片时会自动还原成正常颜色", { n: nAuto })}</b>
              <span className="det">{logLook ? tf("用相机厂商公开的色彩标准换算，观感：{x}。", { x: t(logLook) }) : t("用相机厂商公开的色彩标准换算。")}
                {t("想要别的风格可以上传你自己的 LUT（优先用你的）。")}</span>
              {canEdit && <div style={{ marginTop: 6 }}><button type="button" className="qk-cc-chip" onClick={pickLut} disabled={lutBusy}>{lutBusy ? t("上传中…") : o.lut ? t("换一个 LUT") : t("上传 LUT（.cube）")}</button></div>}
            </div>
          )}
          {v2 && nLut > 0 && (
            <div className="qk-cc-hit amber"><b>{tf("{n} 段 Log 素材（如 N-Log、D-Log M）没有通用的还原公式，不还原的话成片会发灰", { n: nLut })}</b>
              <span className="det">{t("可以上传你相机厂商提供的 .cube LUT 来还原颜色（我们不内置厂商 LUT）。")}</span>
              {canEdit && <div style={{ marginTop: 6 }}><button type="button" className="qk-cc-chip" onClick={pickLut} disabled={lutBusy}>{lutBusy ? t("上传中…") : o.lut ? t("换一个 LUT") : t("上传 LUT（.cube）")}</button></div>}
            </div>
          )}
          {v2 && nAsk > 0 && <div className="qk-cc-note">{tf("{n} 段素材可能是 Log：到素材库确认一下色彩，确认后成片时自动还原", { n: nAsk })}</div>}
          {nHdr > 0 && <div className="qk-cc-note">{tf("{n} 段 HDR 素材：默认转成 SDR（所有平台都能播）；YouTube、抖音可以在高级设置里选 HDR 输出", { n: nHdr })}</div>}
          {nHfr > 0 && <div className="qk-cc-note">{tf("{n} 段高帧率素材会按慢动作播放（可以在高级设置里关掉）", { n: nHfr })}</div>}
          {nAna > 0 && <div className="qk-cc-note">{tf("{n} 段素材识别为变形镜头，会自动去挤压", { n: nAna })}</div>}
        </div>
      )}

      <div className="qk-cc-field"><span className="qk-cc-lb">{t("输出规格")}</span>
        <span className="qk-cc-note">{summary}</span>
        <div className="qk-rs-plan">
          {plan.encodes.length === 1 && channels.length > 1 ? (
            <>
              <div className="qk-rs-enc"><b>{t("所有平台用同一版")}</b><span>{encLine(o, plan.encodes[0])}</span></div>
              {plan.notes.map((n, i) => <div key={i} className="qk-cc-note qk-rs-encnote">{noteText(n, o.fps)}</div>)}
            </>
          ) : plan.encodes.map((e) => {
            // 每一版下面只列这一版的提示（降帧 / 码率封顶 / 只收 H.264 …）——一眼看出是哪个平台那一版改了什么
            const mine = plan.notes.filter((n) => (e.master ? n.platform === VP_MASTER_KEY : e.platforms.includes(n.platform)));
            return (
              <div key={e.name} className="qk-rs-encwrap">
                <div className="qk-rs-enc"><b>{e.master ? t("成片原版（下载、剪辑工程包）") : e.platforms.map(platLabel).join(getLang() === "zh" ? "、" : ", ")}</b>
                  <span>{encLine(o, e)}</span></div>
                {mine.map((n, i) => <div key={i} className="qk-cc-note qk-rs-encnote">{noteText(n, o.fps)}</div>)}
              </div>
            );
          })}
        </div>
        <div><button type="button" className={`qk-rs-adv${adv ? " open" : ""}`} aria-expanded={adv} onClick={() => setAdv((v) => !v)}>
          <svg viewBox="0 0 16 16" aria-hidden="true"><path d="M6 4l4 4-4 4" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" /></svg>
          <span className="lb">{t("高级设置")}</span><small>{t("分辨率、帧率、编码、码率、HDR、LUT")}</small></button></div>
      </div>

      {adv && (
        <div className="qk-rs-advbody">
          <div className="qk-rs-grid">
            <div className="qk-rs-item"><span className="qk-cc-lb">{t("分辨率")}</span>
              <SegSlide size="sm" value={o.res} label={t("分辨率")} accent={accent} onChange={(k) => !dis && set({ res: k })}
                options={RES_KEYS.map((k) => [k, resLabel(k)] as [string, string])} />
              <span className="qk-cc-note">{t("4K 只有 YouTube、抖音、小红书会用上，其他平台自动按各自上限出")}</span></div>
            <div className="qk-rs-item"><span className="qk-cc-lb">{t("帧率")}</span>
              <select className="qk-cc-in" value={o.fps_custom ? "custom" : o.fps} disabled={dis} aria-label={t("帧率")}
                onChange={(e) => {
                  const k = e.target.value;
                  if (k !== "custom") { set({ fps: k, fps_custom: false, fps_text: "" }); return; }
                  const r = fpsCheck(o.fps_text);   // 切到自定义：输入框里原来有合格的值就用它，否则先沿用当前帧率
                  set({ fps_custom: true, fps: r?.key || o.fps });
                }}>
                {["auto", "source"].map((k) => <option key={k} value={k}>{fpsLabel(k)}</option>)}
                {FPS_GROUPS.map((g) => (
                  <optgroup key={g.key} label={(FPS_GROUP_LABEL[g.key] || (() => g.key))()}>
                    {g.keys.map((k) => <option key={k} value={k}>{fpsLabel(k)}</option>)}
                  </optgroup>
                ))}
                <optgroup label={t("自定义帧率")}><option value="custom">{t("手动填写…")}</option></optgroup>
              </select>
              {o.fps_custom && (() => {
                const r = fpsCheck(o.fps_text);
                return (
                  <div className="qk-rs-nums">
                    <label><span>{t("自定义帧率")}</span><input className="qk-cc-in qk-rs-fpsin" inputMode="decimal" value={o.fps_text} disabled={dis}
                      placeholder="23.98" aria-invalid={!!r?.err}
                      onChange={(e) => {
                        const text = e.target.value.replace(/[^\d./]/g, "").slice(0, 16);
                        const c = fpsCheck(text);
                        // 合格 → 存规范值（23.98 → 23.976）；不合格 → 原样带上，保存时后端按同一规则说同一句话（不悄悄沿用旧值）
                        set({ fps_text: text, fps: c?.key || text || o.fps });
                      }} /><em>fps</em></label>
                    <span className={`qk-cc-note${r?.err ? " qk-rs-err" : ""}`} role={r?.err ? "alert" : undefined}>
                      {r?.err ? t(r.err) : r?.key ? tf("按 {n} 帧出", { n: vpFpsLabel(r.key) }) : t("1～240 的整数（如 18）或 1001 制式（如 23.98、30000/1001）")}</span>
                  </div>
                );
              })()}
              <span className="qk-cc-note">{o.fps === "source" ? t("跟随原片：成片前按素材定帧率（最高 120）；超过平台上限的，只把那个平台那一版自动降帧")
                : t("1001 制式（23.976 / 29.97 / 47.952 / 59.94 / 119.88）按原值写进文件，剪辑软件里时间码对得上；超过平台上限的，只把那个平台那一版自动降帧")}</span></div>
            <div className="qk-rs-item"><span className="qk-cc-lb">{t("编码")}</span>
              <SegSlide size="sm" value={o.bit_depth === 10 || o.hdr !== "sdr" ? "hevc" : o.codec} label={t("编码")} accent={accent}
                onChange={(k) => !dis && set(k === "h264" ? { codec: "h264", bit_depth: 8, hdr: "sdr" } : { codec: "hevc" })}
                options={[["h264", t("H.264（最通用）")], ["hevc", t("HEVC（H.265）")]]} /></div>
            <div className="qk-rs-item"><span className="qk-cc-lb">{t("位深")}</span>
              <SegSlide size="sm" value={o.hdr !== "sdr" ? "10" : String(o.bit_depth)} label={t("位深")} accent={accent}
                onChange={(k) => !dis && set(k === "10" ? { bit_depth: 10, codec: "hevc" } : { bit_depth: 8, hdr: "sdr" })}
                options={[["8", "8bit"], ["10", "10bit"]]} />
              <span className="qk-cc-note">{t("10bit 只走 HEVC；只有配合 HDR 时平台才保留 10bit")}</span></div>
            <div className="qk-rs-item"><span className="qk-cc-lb">HDR</span>
              <SegSlide size="sm" value={o.hdr} label="HDR" accent={accent}
                onChange={(k) => !dis && set(k === "sdr" ? { hdr: "sdr" } : { hdr: k, codec: "hevc", bit_depth: 10 })}
                options={[["sdr", "SDR"], ["hlg", "HDR · HLG"], ["pq", "HDR · PQ"]]} />
              <span className="qk-cc-note">{t("只有 YouTube、抖音收 HDR，其他平台自动转成 SDR")}</span></div>
            <div className="qk-rs-item"><span className="qk-cc-lb">{t("码率")}</span>
              <SegSlide size="sm" value={o.rate} label={t("码率")} accent={accent} onChange={(k) => !dis && set({ rate: k })}
                options={[["auto", t("自动")], ["quality", t("画质优先")], ["bitrate", t("指定码率")]]} />
              {o.rate === "quality" && (
                <SegSlide size="sm" value={o.quality} label={t("画质")} accent={accent} onChange={(k) => !dis && set({ quality: k })}
                  options={[["standard", t("标准")], ["high", t("高")], ["max", t("极高")]]} />
              )}
              {o.rate !== "auto" && (
                <div className="qk-rs-nums">
                  {o.rate === "bitrate" && <label><span>{t("平均码率")}</span><input className="qk-cc-in" inputMode="decimal" value={o.mbps} disabled={dis}
                    placeholder="8" onChange={(e) => set({ mbps: e.target.value.replace(/[^\d.]/g, "") })} /><em>Mbps</em></label>}
                  <label><span>{t("峰值上限")}</span><input className="qk-cc-in" inputMode="decimal" value={o.max_mbps} disabled={dis}
                    placeholder={t("自动")} onChange={(e) => set({ max_mbps: e.target.value.replace(/[^\d.]/g, "") })} /><em>Mbps</em></label>
                </div>
              )}
              <span className="qk-cc-note">{o.rate === "auto" ? t("画质优先、按平台推荐值封顶峰值码率") : t("各平台官方上限照样生效（Instagram 25 Mbps、视频号 10 Mbps）")}</span></div>
            {channels.length > 1 && (
              <div className="qk-rs-item"><span className="qk-cc-lb">{t("出片方式")}</span>
                <SegSlide size="sm" value={o.outputs} label={t("出片方式")} accent={accent} onChange={(k) => !dis && set({ outputs: k })}
                  options={[["per_platform", t("各平台各出一版")], ["single", t("出一版兼容")]]} />
                <span className="qk-cc-note">{o.outputs === "single" ? t("只出一个文件，取所有平台都能收的规格") : t("每个平台按自己的上限出；规格一样的平台合用同一个文件")}</span></div>
            )}
            {o.mode === "platform" && (
              <div className="qk-rs-item"><span className="qk-cc-lb">{t("变形镜头倍率")}</span>
                <select className="qk-cc-in" value={String(o.anamorphic)} disabled={dis} onChange={(e) => set({ anamorphic: Number(e.target.value) })}>
                  {ANAMORPHIC.map((x) => <option key={x} value={String(x)}>{x === 1 ? t("不是变形镜头") : `${x}x`}</option>)}
                </select>
                <span className="qk-cc-note">{t("变形镜头拍的视频先按倍率拉宽，再裁成上面的画幅")}</span></div>
            )}
            <div className="qk-rs-item"><span className="qk-cc-lb">{t("慢动作")}</span>
              <SegSlide size="sm" value={o.conform} label={t("慢动作")} accent={accent} onChange={(k) => !dis && set({ conform: k })}
                options={[["auto", t("按素材自动")], ["off", t("不慢放")], ["all", t("高帧率都慢放")]]} />
              <span className="qk-cc-note">{t("高帧率素材（如 120 帧）按成片帧率逐帧播放 = 慢动作")}</span></div>
            <div className="qk-rs-item"><span className="qk-cc-lb">LUT<small>{o.lut ? (o.lut.label || o.lut.name) : t("没有用 LUT")}</small></span>
              <div className="qk-rs-lut">
                {canEdit && <button type="button" className="qk-cc-chip" onClick={pickLut} disabled={lutBusy}>{lutBusy ? t("上传中…") : o.lut ? t("换一个 LUT") : t("上传 LUT（.cube）")}</button>}
                {canEdit && o.lut && <button type="button" className="qk-cc-chip" onClick={() => set({ lut: null })}>{t("不用 LUT")}</button>}
              </div>
              {o.lut && (
                <SegSlide size="sm" value={o.lut_scope} label="LUT" accent={accent} onChange={(k) => !dis && set({ lut_scope: k })}
                  options={[["log", t("只套疑似 Log 的素材")], ["all", t("套到全部视频")]]} />
              )}
              <span className="qk-cc-note">{t("用你相机厂商提供的 Log 转 Rec.709 LUT；厂商 LUT 不能由我们分发，请自行下载")}</span></div>
          </div>
          {encoder && (
            <div className="qk-cc-note qk-rs-enc-line">{tf("编码器：{x}", { x: t(encoder.label || "CPU 软件编码") })}{encoder.gpu ? ` · ${encoder.gpu}` : ""}
              {encoder.nv_422 === "need_stage1" ? ` · ${t("这块显卡的 4:2:2 硬件编解码要等 FFmpeg 升级后才能用上")}` : ""}</div>
          )}
        </div>
      )}
      <input ref={fileRef} type="file" accept=".cube" hidden onChange={(e) => onLut(e.target.files?.[0])} />
    </div>
  );
}
