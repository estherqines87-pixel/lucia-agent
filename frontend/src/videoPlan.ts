// 成片输出选路（专业视频全做）：后端 poc_pharma/shared/video_presets.plan_outputs 的前端同款——「成片」卡里改一下设置，
// 马上看到每个平台会拿到哪一版（分辨率 / 帧率 / 编码 / 码率上限），不用先保存再问后端。与后端用 node 逐条对拍（
// test_v1020_render / test_v1020_fps）；预设数据只来自 videoPresets.gen.ts（后端导出·逐字节锁）。各种帧率：自定义帧率的
// 校验（vpParseFps·与后端 fps_value 同规则）、每个平台按自己的帧率范围换算（vpFitFps·整除降帧 /每帧重复）、所选帧率没有
// 平台用上时另出「成片原版」——都在这里，规则与后端逐条一致。
// ── 成片选路纯函数 开始 ──
import { VIDEO_PRESETS } from "./videoPresets.gen";

export type VpRate = { mode: string; quality?: string; target_mbps: number; max_mbps: number; buf_mbps: number };
export type VpEncode = { name: string; short_side: number; codec: string; bit_depth: number; hdr: string; fps: string | null;
  master: boolean; rate: VpRate; audio_kbps: number; platforms: string[] };
export type VpNote = { kind: string; platform: string; value: string | number | null };
export type VpPlan = { mode: string; encodes: VpEncode[]; per_platform: Record<string, string>; notes: VpNote[];
  fps: string | null };   // fps = 合成帧率（主版本 / 工程包都按它·帧率还不确定 = null）
export type VpSpec = { aspect?: string; fps?: string | number; res?: string; codec?: string; hdr?: string; bit_depth?: number;
  rate?: { mode?: string; quality?: string; mbps?: number; max_mbps?: number } | null; outputs?: string; frame_mode?: string;
  source_fit?: string; matte_in?: string; anamorphic?: number; conform?: string; lut_scope?: string };

const P: any = VIDEO_PRESETS;
const RES: Record<string, number> = Object.fromEntries(P.res.map((r: any) => [r.key, r.short]));
const FPS: Record<string, [number, number]> = Object.fromEntries(P.fps.map((f: any) => [f.key, [f.num, f.den]]));
const PRESET_OF: Record<string, string> = Object.fromEntries(P.fps.map((f: any) => [`${f.num}/${f.den}`, f.key]));
const ASPECTS: Record<string, [number, number]> = Object.fromEntries(P.aspects.map((a: any) => [a.key, [a.w, a.h]]));
const [FPS_LO, FPS_HI]: [number, number] = [P.fps_range[0], P.fps_range[1]];
const DEFAULT_KEY = "_default";
export const VP_MASTER_KEY = "_master";
export const VP_FPS_BAD = "帧率不在可选范围内";
export const VP_FPS_BAD_FORM = "自定义帧率只能是整数（如 18）或 1001 制式（如 23.976、30000/1001）";
export const VP_FPS_BAD_RANGE = "帧率要在 1～240 帧之间";

/** 画幅键 → 宽/高（预设或「W:H」·1:4～4:1）；认不出 → null。 */
export function vpRatio(aspect: unknown): number | null {
  const s = String(aspect ?? "").trim();
  if (ASPECTS[s]) return ASPECTS[s][0] / ASPECTS[s][1];
  const m = /^(\d{1,5}(?:\.\d{1,3})?):(\d{1,5}(?:\.\d{1,3})?)$/.exec(s);
  if (!m) return null;
  const a = Number(m[1]), b = Number(m[2]);
  if (!(b > 0)) return null;
  const r = a / b;
  return r >= 0.25 && r <= 4 ? r : null;
}

/** 比例 + 档位短边 → 成片宽高（偶数·与后端 frame_size 同口径）。 */
export function vpFrameSize(ratio: number, short: number): [number, number] {
  const rl = ratio >= 1 ? ratio : 1 / ratio;
  const wide = rl >= 16 / 9 - 1e-12 && rl <= 256 / 135 + 1e-12 ? rl : 16 / 9;
  const [bw, bh] = ratio >= 1 ? [short * wide, short] : [short, short * wide];
  let w: number, h: number;
  if (bw / bh > ratio + 1e-12) { h = bh; w = h * ratio; } else { w = bw; h = w / ratio; }
  const ev = (x: number) => Math.max(2, Math.round(x / 2) * 2);
  return [ev(w), ev(h)];
}

function num(v: unknown): number | null {
  if (v === null || v === undefined || typeof v === "boolean" || v === "") return null;
  const f = Number(v);
  return Number.isFinite(f) ? f : null;
}

// ── 帧率（有理数·只用整数运算：整数 [n,1]、1001 制式 [m×1000, 1001]）──
type Fr = [number, number];
function gcd(a: number, b: number): number { while (b) [a, b] = [b, a % b]; return Math.abs(a); }
/** 任意分数 → 规范写法；不是整数也不是 1001 制式 → null（与后端 _valid_form + fps_parts 一致）。 */
function frNorm(n: number, d: number): Fr | null {
  if (!(n > 0 && d > 0)) return null;
  const g = gcd(n, d);
  n /= g; d /= g;
  if (d === 1) return [n, 1];
  const a = n * 1001, b = d * 1000;
  return a % b === 0 ? [(a / b) * 1000, 1001] : null;
}
const frVal = (f: Fr): number => f[0] / f[1];
const frEq = (a: Fr, b: Fr): boolean => a[0] === b[0] && a[1] === b[1];
/** 规范分数 → 键：预设键（"119.88"）；其它整数 "18"；其它 1001 制式 "18000/1001"。 */
function frKey(f: Fr): string { return PRESET_OF[`${f[0]}/${f[1]}`] || (f[1] === 1 ? String(f[0]) : `${f[0]}/${f[1]}`); }

/** 帧率的任意写法 → { key } 或 { err }（人话·与后端 video_presets.fps_value 同规则：只收整数或 1001 制式、1～240 帧；
 *  小数离 1001 制式 <0.006 就当 1001 制式（23.98 = 24000/1001）、离整数 ≤0.0015 就当整数；「a/b」按原值不近似）。 */
export function vpParseFps(v: unknown): { key: string; err?: undefined } | { key?: undefined; err: string } {
  if (v === null || v === undefined || typeof v === "boolean") return { err: VP_FPS_BAD };
  if (typeof v === "string" && FPS[v.trim()]) return { key: v.trim() };
  let n: number, d: number, exact = true;
  if (Array.isArray(v)) {
    if (v.length !== 2 || !v.every((x) => typeof x === "number" && Number.isInteger(x))) return { err: VP_FPS_BAD };
    [n, d] = [v[0] as number, v[1] as number];
  } else if (typeof v === "number") {
    if (!Number.isFinite(v)) return { err: VP_FPS_BAD };
    if (Number.isInteger(v)) [n, d] = [v, 1];
    else { const s = String(Math.round(v * 10000) / 10000); const m = /^(\d+)(?:\.(\d+))?$/.exec(s); if (!m) return { err: VP_FPS_BAD };
      [n, d] = [Number(m[1] + (m[2] || "")), 10 ** (m[2] || "").length]; exact = false; }
  } else if (typeof v === "string" && v.includes("/")) {
    const parts = v.split("/").map((x) => x.trim());
    if (parts.length !== 2 || !/^\d{1,7}$/.test(parts[0]) || !/^\d{1,7}$/.test(parts[1])) return { err: VP_FPS_BAD };
    const [a, b] = parts;
    [n, d] = [Number(a), Number(b)];
  } else if (typeof v === "string" && /^\d{1,3}(?:\.\d{1,4})?$/.test(v.trim())) {
    const [ip, fp = ""] = v.trim().split(".");
    [n, d] = [Number(ip + fp), 10 ** fp.length]; exact = false;
  } else return { err: VP_FPS_BAD };
  if (!(d > 0) || !(n > 0)) return { err: VP_FPS_BAD };
  const g0 = gcd(n, d);
  n /= g0; d /= g0;
  if (!exact && d !== 1) {
    const ni = Math.round(n / d), m = Math.round((n * 1001) / (d * 1000));
    if (Math.abs(n - ni * d) * 10000 <= 15 * d) [n, d] = [ni, 1];
    else if (m >= 1 && Math.abs(n * 1001 - m * 1000 * d) * 1000 < 6 * d * 1001) [n, d] = [m * 1000, 1001];
  }
  const f = frNorm(n, d);
  if (!f) return { err: VP_FPS_BAD_FORM };
  if (!(frVal(f) >= FPS_LO && frVal(f) <= FPS_HI)) return { err: VP_FPS_BAD_RANGE };
  return { key: frKey(f) };
}

/** 键 → 规范分数（预设键 / 自定义键）。 */
function frOf(key: string): Fr | null {
  if (FPS[key]) return FPS[key];
  const r = vpParseFps(key);
  if (!r.key) return null;
  if (FPS[r.key]) return FPS[r.key];
  return r.key.includes("/") ? [Number(r.key.split("/")[0]), 1001] : [Number(r.key), 1];
}

/** 界面上的帧率数字：预设键原样；自定义 1001 制式三位小数（18000/1001 → 17.982）。 */
export function vpFpsLabel(key: string): string {
  if (FPS[key]) return key;
  const f = frOf(key);
  if (!f) return key;
  return f[1] === 1 ? String(f[0]) : frVal(f).toFixed(3).replace(/0+$/, "").replace(/\.$/, "");
}

/** 平台的帧率范围（官方下限 ～ 上限）；没选平台 = 1～240。 */
export function vpFpsWindow(p: string): [number, number] {
  const pr = preset(p);
  return [Number(pr.fps_min || FPS_LO), Number(pr.fps_max || FPS_HI)];
}

/** 成片帧率放进平台范围（与后端 fit_fps 逐条一致）：超上限整除降帧到范围内最高、低于下限每帧重复到范围内最低；
 *  同方向优先标准预设；一个整除 / 整倍都没有 → 范围内最接近的预设。 */
export function vpFitFps(fr: Fr, lo: number, hi: number): Fr {
  const v = frVal(fr);
  if (lo > hi || (v >= lo && v <= hi)) return fr;
  const down = v > hi, cands: Fr[] = [];
  for (let k = 2; k <= 240; k++) {
    const c = down ? frNorm(fr[0], fr[1] * k) : frNorm(fr[0] * k, fr[1]);
    if (c && frVal(c) >= lo && frVal(c) <= hi) cands.push(c);
  }
  const pre = cands.filter((c) => PRESET_OF[`${c[0]}/${c[1]}`]);
  const pool = pre.length ? pre : cands;
  if (pool.length) return pool.reduce((a, b) => (down ? (frVal(b) > frVal(a) ? b : a) : (frVal(b) < frVal(a) ? b : a)));
  const inside = Object.values(FPS).filter((c) => frVal(c) >= lo && frVal(c) <= hi);
  if (!inside.length) return fr;
  return inside.reduce((a, b) => {
    const da = Math.abs(frVal(a) - v), db = Math.abs(frVal(b) - v);
    return db < da || (db === da && frVal(b) < frVal(a)) ? b : a;
  });
}

function parseFps(v: unknown): string | null {
  const r = vpParseFps(v);
  return r.key ?? null;
}

function resClass(short: number): number {
  const cls = Object.keys(P.yt_sdr).map(Number);
  let best = cls[0];
  for (const c of cls) if (Math.abs(c - short) < Math.abs(best - short)) best = c;
  return best;
}

/** YouTube 推荐上传码率；高于 60 帧按帧数线性外推（最多按 120 帧算）——整数运算，与后端有理数算法逐分一致。 */
export function vpTargetMbps(short: number, fps: number | Fr, hdr: boolean): number {
  const [std, high] = (hdr ? P.yt_hdr : P.yt_sdr)[String(resClass(short))];
  const f: Fr = Array.isArray(fps) ? fps : [fps, 1];
  if (frVal(f) > 60.5) {
    const [n, d] = frVal(f) > 120 ? [120, 1] : f;
    const h10 = Math.round(high * 10), q = h10 * n * 10, r = 60 * d;
    return Math.floor((2 * q + r) / (2 * r)) / 100;
  }
  return frVal(f) >= 47 ? high : std;
}

function r2(x: number): number { return Math.round(x * 100) / 100; }
/** 峰值封顶 = 目标 × cap_factor，按分整数四舍五入（与后端 cap_of 同算法·17.985 → 17.99）。 */
function capOf(tgt: number): number {
  const num = Math.round(P.cap_factor * 1000), cents = Math.round(tgt * 100);
  return Math.floor((2 * cents * num + 1000) / 2000) / 100;
}
function fmt(x: number): string { return Number.isInteger(x) ? String(x) : String(x); }
function resName(short: number): string {
  for (const r of P.res) if (r.short === short) return r.key;
  return `${short}p`;
}
function preset(p: string): any { return P.platforms[p] || P.platforms[DEFAULT_KEY]; }
function mbCount(w: number, h: number): number { return Math.ceil(w / 16) * Math.ceil(h / 16); }
/** H.264 这个尺寸 + 帧率超出 Level 5.2 → 要 Level 6.x（4K 超过 60 帧）。 */
export function vpH264Level6(w: number, h: number, fps: number): boolean {
  const mbs = mbCount(w, h);
  return mbs > P.h264_l52[1] || mbs * fps > P.h264_l52[0] + 1e-6;
}

/** 存库规格 + 目标平台 → 出几版、每版什么规格、每个平台拿哪一版（与后端 plan_outputs 逐条一致）。 */
export function vpPlan(spec: VpSpec, channels: readonly string[], fpsResolved?: string | number): VpPlan {
  const chans = channels.filter(Boolean).length ? channels.filter(Boolean) : [DEFAULT_KEY];
  const mode = spec.outputs || "per_platform";
  const single = mode === "single" && chans.length > 1;
  const wantShort = RES[String(spec.res || P.default_res)] ?? RES[P.default_res];
  const wantCodec = spec.codec || "h264";
  const wantHdr = spec.hdr || "sdr";
  const wantBd = Number(spec.bit_depth || 8);
  const rateIn: any = spec.rate && typeof spec.rate === "object" ? spec.rate : {};
  const ratio = vpRatio(spec.aspect) ?? 9 / 16;
  const vertical = ratio < 1;
  const box = spec.frame_mode === "source" && spec.source_fit === "scope_matte" ? (vpRatio(spec.matte_in || "16:9") ?? 16 / 9) : ratio;
  const fh = fpsResolved === undefined || fpsResolved === null ? spec.fps : fpsResolved;
  let fkey: string | null = null;
  if (((typeof fh === "number" && Number.isInteger(fh)) || typeof fh === "string") && !P.fps_modes.includes(String(fh))) fkey = parseFps(fh);
  const f: Fr | null = fkey ? frOf(fkey) : null;
  const notes: VpNote[] = [];
  const note = (kind: string, platform: string, value: string | number | null = null) => {
    if (!notes.some((n) => n.kind === kind && n.platform === platform && n.value === value)) notes.push({ kind, platform, value });
  };
  type Want = { short_side: number; codec: string; bit_depth: number; hdr: string; fps: string | null; cap_mbps: number | null; audio_kbps: number };
  const playNote = (p: string, short: number, g: Fr) => {
    const play = preset(p).fps_play;   // 抖音：1080p 及以下最高按 30 帧播放（官方表）——只提示怎么拿到高帧率播放
    if (play && short < Number(play[0]) && frVal(g) > Number(play[1]) + 0.5) note("fps_play", p, resName(Number(play[0])));
  };
  const one = (p: string, fpsNote = true): Want => {
    const pr = preset(p);
    let mx = Number(pr.max_res);
    if (vertical && pr.vertical_max_res) mx = Math.min(mx, Number(pr.vertical_max_res));
    const short = Math.min(wantShort, mx);
    if (short < wantShort) note("max_res", p, resName(mx));
    let codec = pr.codecs.includes(wantCodec) ? wantCodec : pr.codecs[0];
    if (codec !== wantCodec) note("h264_only", p);
    const hdr = pr.hdr.includes(wantHdr) ? wantHdr : "sdr";
    if (hdr !== wantHdr) note("no_hdr", p);
    let bd = codec === "hevc" ? wantBd : 8;
    if (hdr !== "sdr") { codec = "hevc"; bd = 10; }
    let fo: string | null = null;
    if (f) {
      const g = vpFitFps(f, ...vpFpsWindow(p));
      fo = frKey(g);
      if (fpsNote && !frEq(g, f)) note(frVal(g) < frVal(f) ? "fps_cap" : "fps_up", p, fo);
      if (fpsNote) playNote(p, short, g);
    }
    return { short_side: short, codec, bit_depth: bd, hdr, fps: fo, cap_mbps: pr.cap_mbps ?? null, audio_kbps: Number(pr.audio_kbps) };
  };
  const wants: Record<string, Want> = {};
  if (single) {
    const parts = chans.map((p) => one(p, false));
    const caps = parts.map((x) => x.cap_mbps).filter((x): x is number => !!x);
    const merged: Want = {
      short_side: Math.min(...parts.map((x) => x.short_side)),
      codec: parts.every((x) => x.codec === "hevc") ? "hevc" : "h264",
      hdr: parts.every((x) => x.hdr === parts[0].hdr) ? parts[0].hdr : "sdr",
      cap_mbps: caps.length ? Math.min(...caps) : null,
      audio_kbps: Math.max(...parts.map((x) => x.audio_kbps)), bit_depth: 8, fps: null,
    };
    merged.bit_depth = merged.hdr !== "sdr" ? 10 : (merged.codec === "hevc" ? Math.min(...parts.map((x) => x.bit_depth)) : 8);
    if (merged.hdr !== "sdr") merged.codec = "hevc";
    if (f) {
      const wins = chans.map(vpFpsWindow);
      const g = vpFitFps(f, Math.max(...wins.map((w) => w[0])), Math.min(...wins.map((w) => w[1])));
      merged.fps = frKey(g);
      chans.forEach((p, i) => {
        const [lo, hi] = wins[i];
        if (!frEq(g, f) && !(frVal(f) >= lo && frVal(f) <= hi)) note(frVal(g) < frVal(f) ? "fps_cap" : "fps_up", p, merged.fps);
        playNote(p, merged.short_side, g);
      });
    }
    for (const p of chans) wants[p] = merged;
  } else for (const p of chans) wants[p] = one(p);

  const rateFor = (short: number, fps: number | Fr, hdrOn: boolean, hard: number | null, p: string): VpRate => {
    const tgt = vpTargetMbps(short, fps, hdrOn);
    const cap = capOf(tgt);
    const rmode = String(rateIn.mode || "auto");
    const userMax = num(rateIn.max_mbps);
    let rate: VpRate;
    if (rmode === "bitrate") {
      const mb = num(rateIn.mbps) || tgt;
      const mx = userMax || Math.max(mb, r2(mb * P.cap_factor));
      rate = { mode: "vbr", target_mbps: mb, max_mbps: Math.max(mb, mx), buf_mbps: 0 };
    } else {
      const q = rmode === "quality" ? String(rateIn.quality || "high") : "high";
      rate = { mode: "crf", quality: q, target_mbps: tgt, max_mbps: userMax || cap, buf_mbps: 0 };
    }
    if (hard && rate.max_mbps > hard) {
      note("cap", p, fmt(hard));
      rate.max_mbps = hard;
      rate.target_mbps = Math.min(rate.target_mbps, hard);
    }
    rate.buf_mbps = r2(rate.max_mbps * P.buf_factor);
    return rate;
  };

  let encodes: VpEncode[] = [];
  let per: Record<string, string> = {};
  for (const p of chans) {
    const w = wants[p];
    const wf = w.fps ? frOf(w.fps) : null;
    const rate = rateFor(w.short_side, wf || 30, w.hdr !== "sdr", w.cap_mbps, p);
    const same = (e: VpEncode) => e.short_side === w.short_side && e.codec === w.codec && e.bit_depth === w.bit_depth
      && e.hdr === w.hdr && e.fps === w.fps && !e.master && e.audio_kbps === w.audio_kbps && JSON.stringify(e.rate) === JSON.stringify(rate);
    let hit = encodes.find(same);
    if (!hit) {
      hit = { short_side: w.short_side, codec: w.codec, bit_depth: w.bit_depth, hdr: w.hdr, fps: w.fps, master: false, rate,
        audio_kbps: w.audio_kbps, name: `e${encodes.length}`, platforms: [] };
      encodes.push(hit);
    }
    hit.platforms.push(p);
    per[p] = hit.name;
  }
  encodes = [...encodes].sort((a, b) => (Number(a.hdr !== "sdr") - Number(b.hdr !== "sdr")) || (Number(a.name.slice(1)) - Number(b.name.slice(1))));
  // 主版本的帧率必须 = 合成帧率：同一合成域里按所选帧率出的那一版排最前；没有 → 另出成片原版（与后端同）
  const comp = single ? wants[chans[0]].fps : fkey;
  if (f && fkey && !single) {
    const dom = (e: VpEncode) => `${e.hdr !== "sdr" || e.bit_depth === 10 ? 10 : 8}|${e.hdr}`;
    const hitI = encodes.findIndex((e) => e.fps === fkey && dom(e) === dom(encodes[0]));
    if (hitI < 0) {
      const b = encodes[0];
      encodes.unshift({ short_side: b.short_side, codec: b.codec, bit_depth: b.bit_depth, hdr: b.hdr, fps: fkey, master: true,
        rate: rateFor(b.short_side, f, b.hdr !== "sdr", null, ""), audio_kbps: b.audio_kbps, name: "_m", platforms: [] });
    } else if (hitI > 0) encodes.unshift(...encodes.splice(hitI, 1));
  }
  const ren: Record<string, string> = Object.fromEntries(encodes.map((e, i) => [e.name, `e${i}`]));
  encodes = encodes.map((e) => ({ ...e, name: ren[e.name] }));
  per = Object.fromEntries(Object.entries(per).map(([p, n]) => [p, ren[n]]));
  for (const e of encodes) {
    const ef = e.fps ? frOf(e.fps) : null;
    if (e.codec === "h264" && ef) {
      const [fw, fhh] = vpFrameSize(box, e.short_side);
      if (vpH264Level6(fw, fhh, frVal(ef))) note("h264_l6", e.platforms.length ? e.platforms[0] : VP_MASTER_KEY);
    }
  }
  return { mode, encodes, per_platform: per, notes, fps: comp };
}
// ── 成片选路纯函数 结束 ──
