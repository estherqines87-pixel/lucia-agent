// 素材整理（专业视频·「第二阶段、第三阶段」·后端 poc_pharma/shared/media_organize.py）素材库里的：镜头分段视图 / 废片与
// 「标错了」/ 重复分组与「保留这个」/ 画面内容（固定标签 + 一句描述）/ 讲话内容（带时间点·点一下跳过去）。铁律同素材库：
// 按钮只做确定性动作（不经 AI）；文件一律带鉴权取成 blob（contentFileUrl）；人改判不改草稿内容（不回草稿·不动内容指纹）；
// 鼠标经过只高亮、点了才开；依据与可信度一律写出来；标签只出固定表里的中文名（英 / 马在词典）；不认人脸、不出人名。演示
// 模式（未连后端）：行业中性的演示数据，改判只改本页状态，不发请求。
import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { contentFileUrl, hasBackend, mediaLibraryApi } from "./api";
import { getLang, t, td, tf, useLang } from "./i18n";
import { QsBtn, QsLink, QsModal, QsSkelRow, QsX } from "./SysUI";
import SegSlide from "./SegSlide";
import type { LibItem } from "./MediaLibrary";

// ── 类型（以后端 media_organize.summary / shots_view / media_library_api.media_sift_get 为准）────────────
export type SDet = { value?: any; conf?: string; rule?: string; evidence?: string; pct?: number; score?: number; sec?: number;
  reasons?: string[]; shots?: number[] };
export type SiftSum = { state: string; stages?: Record<string, string>; failed?: string[]; waste: SDet[]; waste_cleared?: boolean;
  shots: number; bad_shots: number; tags: string[]; desc?: string; desc_en?: string; speech?: boolean; lang?: string;
  dup?: { groups: number; extra: number; ids: string[] } | null };
export type Hit = { type: string; tag?: string; conf?: string; shot?: number | null; text?: string; t?: number; e?: number };
export type DupMember = { key: string; draft_id: number; media_id: string; shot?: number | null; label?: string; draft_title?: string;
  kind?: string; in?: number | null; out?: number | null; dur?: number | null; w?: number | null; h?: number | null; size?: number | null;
  asset_waste?: boolean; keeper: boolean; thumb_url?: string | null; src?: string };
export type DupGroup = { id: string; rule: string; conf: string; dist: number; keeper: string; manual?: boolean; members: DupMember[] };
type ShotV = { n: number; in: number; out: number; exact?: boolean; cut?: string; rep?: number; thumb_url?: string | null;
  flags: SDet[]; auto_flags: SDet[]; cleared: boolean; tags: string[]; desc: string; src?: string };
type Seg = { s: number; e: number; t: string };
export type SiftDetail = { item: LibItem; shots: ShotV[]; waste: { auto: SDet[]; effective: SDet[]; cleared: boolean };
  vis: { tags: SDet[]; desc: string; desc_en: string; via?: string[]; frames?: number } | null;
  speech: { state: string; lang: string; engines?: string[]; segs: Seg[] } | null;
  stages: Record<string, string>; errors?: Record<string, string>; play_url?: string | null; duration?: number | null;
  ai?: { tier: string; reason: string } };
type Toast = (m: string) => void;

// ── 固定文字（中文原文·英 / 马在词典）──────────────────────────────────────
export const TAG_LB: Record<string, string> = {
  person: "人物", group: "多人", talking: "口播讲解", hands: "手部操作", product: "产品特写", store: "门店", storefront: "门头招牌",
  office: "办公室", warehouse: "仓库车间", outdoor: "户外", event: "活动现场", food: "餐饮美食", text: "文字画面", screen: "屏幕录制",
  aerial: "航拍", closeup: "特写", wide: "全景", night: "夜景",
};
export const WASTE_LB: Record<string, string> = {
  black: "黑场", white: "全白或过曝", blur: "严重模糊", short: "过短", covered_head: "开头被遮挡", covered_tail: "结尾被遮挡",
  covered: "整段被遮挡", pocket: "疑似误触录像", all_bad: "整段都是废镜头",
};
export const AI_REASON: Record<string, string> = {
  no_service: "本机识别服务没有启用，画面和讲话暂不识别（镜头切分、废片和重复照常）",
  low_memory: "机器内存紧张，先只做镜头切分、废片和重复，画面和讲话稍后再识别",
  small_host: "机器内存较小，只做镜头切分、废片和重复",
  lite: "机器内存紧张，画面只看一张代表帧、讲话用轻量识别",
  env_off: "画面和讲话识别已关闭",
  flag_off: "本企业关闭了本机识图",
  no_points: "积分不足，充值后自动继续识别画面和讲话",   // hosted 积分用完（后端 _ai_state 给 no_points）
};
const CONF: Record<string, string> = { high: "可信度高", medium: "可信度中", low: "可信度低" };
const DUP_RULE: Record<string, string> = { D1: "同一个文件", D2: "照片画面几乎一样", D3: "镜头画面几乎一样" };
export const tagLabel = (k: string) => t(TAG_LB[k] || k);
export const wasteLabel = (d: SDet) => t(WASTE_LB[String(d.value || "")] || String(d.value || ""));
export const confLabel = (c?: string) => (c ? t(CONF[c] || c) : "");
const P = () => (getLang() === "zh" ? { c: "：", o: "（", e: "）", s: "，" } : { c: ": ", o: " (", e: ")", s: ", " });

/** 依据（按规则号出人话·数字代入·不露技术参数）。 */
export function whyText(d: SDet): string {
  switch (d.rule) {
    case "W1": return tf("黑画面占 {n}%", { n: d.pct ?? 0 });
    case "W2": return tf("白画面占 {n}%，几乎没有内容", { n: d.pct ?? 0 });
    case "W3": return tf("模糊画面占 {n}%", { n: d.pct ?? 0 });
    case "W4": return tf("只有 {n} 秒", { n: d.sec ?? 0 });
    case "W5": return tf("几乎没有细节、偏暗或偏红的画面占 {n}%，像手指挡住了镜头", { n: d.pct ?? 0 });
    case "W6": return t("很短，而且每一段都是废镜头");
    case "W7": return t("每一段都是废镜头");
    case "V1": return tf("{n} 张代表帧里都识别到", { n: (d.shots || []).length || 2 });
    case "V2": return t("一张代表帧里识别到");
    case "V3": return t("从画面描述里按关键词对上");
    default: return "";
  }
}
export function tc(sec?: number | null): string {
  const v = Math.max(0, Number(sec || 0));
  const m = Math.floor(v / 60);
  const s = v - m * 60;
  return `${m}:${s < 10 ? "0" : ""}${s.toFixed(1)}`;
}
export const descOf = (x: { desc?: string; desc_en?: string } | null | undefined) =>
  (getLang() !== "zh" && x?.desc_en ? x.desc_en : td(x?.desc || ""));
const itemThumb = (did: number, mid: string) => `/api/content/drafts/${did}/media/${mid}/thumb`;

// 带鉴权的图（演示用 data: 直接给）
function useSrc(path?: string | null): string {
  const [u, setU] = useState("");
  useEffect(() => {
    if (!path) { setU(""); return; }
    if (path.startsWith("data:")) { setU(path); return; }
    let alive = true;
    contentFileUrl(path).then((x) => { if (alive) setU(x); }).catch(() => { if (alive) setU(""); });
    return () => { alive = false; };
  }, [path]);
  return u;
}
function Pic({ path, ratio }: { path?: string | null; ratio?: string }) {
  const u = useSrc(path);
  return <span className="qk-ml-pic" style={ratio ? { aspectRatio: ratio } : undefined}>{u ? <img src={u} alt="" /> : null}</span>;
}

// ── 格子上的小标记与搜索命中 ──────────────────────────────────────────────
export function siftBadges(s?: SiftSum | null): { waste: string; dup: boolean } {
  const w = (s?.waste || [])[0];
  return { waste: w ? wasteLabel(w) : "", dup: !!(s?.dup && s.dup.extra > 0) };
}
export function HitLine({ hits }: { hits?: Hit[] }) {
  useLang();
  const h = (hits || [])[0];
  if (!h) return null;
  const pc = P();
  if (h.type === "speech") return <span className="qk-ml-hit"><b>{tc(h.t)}</b>{` “${td(h.text || "")}”`}</span>;
  if (h.type === "tag") return <span className="qk-ml-hit">{t("画面")}{pc.c}{tagLabel(String(h.tag || ""))}{h.shot ? ` · ${tf("第 {n} 段", { n: h.shot })}` : ""}</span>;
  return <span className="qk-ml-hit">{t("画面")}{pc.c}{td(h.text || "")}</span>;
}

// ── 单个素材：镜头分段 / 画面内容 / 讲话内容 ───────────────────────────────
export function AssetSheet({ it, demo, toast, q, jump, onClose, onChanged, onProbe }: {
  it: LibItem; demo: boolean; toast: Toast; q?: string; jump?: number | null; onClose: () => void; onChanged: () => void; onProbe: () => void;
}) {
  useLang();
  const [det, setDet] = useState<SiftDetail | null>(null);
  const [err, setErr] = useState("");
  const [gen, setGen] = useState(0);
  const kind = it.kind === "transcode" ? "" : it.kind;
  const tabs: Array<[string, string]> = [];
  if (kind === "video") tabs.push(["shots", t("镜头分段")]);
  if (kind === "video" || kind === "image") tabs.push(["visual", t("画面内容")]);
  if (kind === "video" || kind === "audio") tabs.push(["speech", t("讲话内容")]);
  const [tab, setTab] = useState<string>(jump != null && (kind === "video" || kind === "audio") ? "speech" : (tabs[0]?.[0] || "visual"));
  const [at, setAt] = useState<number | null>(jump ?? null);
  useEffect(() => {
    if (demo || !hasBackend()) { setDet(demoDetail(it)); return; }
    let alive = true;
    mediaLibraryApi.sift(it.draft_id, it.media_id).then((r: any) => { if (alive) { setDet(r); setErr(""); } })
      .catch((e: any) => { if (alive) setErr(td(e?.detail || "") || t("暂时取不到，稍后再看")); });
    return () => { alive = false; };
  }, [it.draft_id, it.media_id, demo, gen]);   // eslint-disable-line react-hooks/exhaustive-deps

  const mark = async (body: { kind: string; value: string; shot?: number | null }, ok: string) => {
    if (demo || !hasBackend()) { setDet((d) => (d ? demoMark(d, body) : d)); toast(t("演示模式 · 已在本页记住")); onChanged(); return; }
    try {
      await mediaLibraryApi.mark(it.draft_id, it.media_id, { kind: body.kind, value: body.value, shot: body.shot ?? null });
      toast(ok); setGen((g) => g + 1); onChanged();
    } catch (e: any) { toast(td(e?.detail || "") || t("没改上，请稍后再试")); }
  };
  const pc = P();
  const st = det?.stages || {};
  const busy = ["p1", "vis", "asr"].some((k) => st[k] && st[k] !== "done");
  const stName: Record<string, string> = { p1: "镜头切分", vis: "画面识别", asr: "讲话转写" };
  const w = det?.waste;
  return (
    <QsModal onClose={onClose} width={860} label={t("素材整理")}>
      <div className="qk-ml-ed qk-ml-sx">
        <div className="qk-ml-ed-hd">
          <span className="pv"><Pic path={it.src || it.thumb_url} /></span>
          <div style={{ minWidth: 0, flex: 1 }}>
            <div className="tt">{it.label || t("素材")}</div>
            <div className="sub">{it.draft_title ? td(it.draft_title) : t("未命名内容")}</div>
            {busy && <div className="qk-ml-s-busy">{t("正在整理")}{pc.c}{Object.entries(st).map(([k, v]) =>
              `${t(stName[k] || k)}${v === "done" ? " ✓" : " …"}`).join(" · ")}</div>}
          </div>
          <QsBtn sm onClick={onProbe}>{t("拍摄参数")}</QsBtn>
          <QsX onClick={onClose} />
        </div>
        {err ? <div className="qs-note">{err}</div> : !det ? [0, 1, 2].map((i) => <QsSkelRow key={i} i={i} />) : (<>
          {w && (w.effective.length > 0 || w.cleared) && (
            <div className={`qk-ml-s-waste${w.cleared ? " off" : ""}`}>
              {w.cleared ? <>
                <span>{t("已改为不是废片")}{w.auto[0] ? `${pc.o}${t("原判")}${pc.c}${wasteLabel(w.auto[0])}${pc.e}` : ""}</span>
                <QsLink onClick={() => mark({ kind: "waste", value: "auto" }, t("已恢复自动判断"))}>{t("恢复自动判断")}</QsLink>
              </> : <>
                <span><b>{t("自动判为废片")}{pc.c}{w.effective.map(wasteLabel).join(" · ")}</b>
                  <small>{w.effective.map((d) => [whyText(d), confLabel(d.conf)].filter(Boolean).join(" · ")).join("；")}</small></span>
                <QsBtn sm onClick={() => mark({ kind: "waste", value: "not_waste" }, t("已改为不是废片"))}>{t("标错了，不是废片")}</QsBtn>
              </>}
            </div>
          )}
          {tabs.length > 1 && <div style={{ padding: "2px 0 4px" }}><SegSlide size="sm" value={tab} options={tabs} onChange={setTab} label={t("素材整理")} /></div>}
          {tab === "shots" && <ShotsView det={det} it={it} onMark={mark} onJump={(x) => { setAt(x); setTab("speech"); }} hasSpeech={!!det.speech} />}
          {tab === "visual" && <VisualView det={det} />}
          {tab === "speech" && <SpeechView det={det} it={it} demo={demo} q={q} at={at} setAt={setAt} />}
        </>)}
      </div>
    </QsModal>
  );
}

function ShotsView({ det, it, onMark, onJump, hasSpeech }: { det: SiftDetail; it: LibItem;
  onMark: (b: { kind: string; value: string; shot?: number | null }, ok: string) => void; onJump: (t: number) => void; hasSpeech: boolean }) {
  useLang();
  const pc = P();
  const shots = det.shots || [];
  if (!shots.length) {
    return <div className="qs-note" style={{ padding: "14px 0" }}>{(det.stages.p1 && det.stages.p1 !== "done") ? t("镜头还在切分中，请稍后再看")
      : det.errors?.p1 ? t("这个视频没能切分镜头") : t("没有分出镜头")}</div>;
  }
  return (
    <>
      <div className="qk-ml-s-note">{tf("共 {n} 段", { n: shots.length })}{shots.some((s) => s.flags.length) ? ` · ${tf("{n} 段是废镜头", { n: shots.filter((s) => s.flags.length).length })}` : ""}
        {` · ${tf("在对话里说「{x} 的第 2 段」，就能把那一段剪进视频", { x: it.label || t("这个素材") })}`}</div>
      <div className="qk-ml-s-shots">
        {shots.map((s) => (
          <div key={s.n} className={`qk-ml-s-shot${s.flags.length ? " bad" : ""}`}>
            <Pic path={s.src || s.thumb_url} ratio="16 / 10" />
            <div className="ln"><b>{tf("第 {n} 段", { n: s.n })}</b><span>{tc(s.in)} – {tc(s.out)}</span></div>
            {s.flags.length > 0 && <div className="fl">
              <span className="qk-ml-s-pill">{s.flags.map(wasteLabel).join(" · ")}</span>
              <small>{s.flags.map((d) => [whyText(d), confLabel(d.conf)].filter(Boolean).join(" · ")).join("；")}</small>
              <QsLink onClick={() => onMark({ kind: "waste", value: "not_waste", shot: s.n }, t("已改为不是废片"))}>{t("标错了")}</QsLink>
            </div>}
            {s.cleared && <div className="fl"><small>{t("已改为不是废片")}</small>
              <QsLink onClick={() => onMark({ kind: "waste", value: "auto", shot: s.n }, t("已恢复自动判断"))}>{t("恢复")}</QsLink></div>}
            {(s.tags.length > 0 || s.desc) && <div className="tg">{s.tags.slice(0, 3).map((k) => <span key={k}>{tagLabel(k)}</span>)}
              {s.desc && <small>{td(s.desc)}</small>}</div>}
            {hasSpeech && <QsLink onClick={() => onJump(Number(s.in || 0))}>{t("听这一段说了什么")}</QsLink>}
            {!s.exact && s.n > 1 && <small className="ex">{pc.o}{t("切点按抽样估计，入出点已留余量")}{pc.e}</small>}
          </div>
        ))}
      </div>
    </>
  );
}

function VisualView({ det }: { det: SiftDetail }) {
  useLang();
  const v = det.vis;
  if (!v) {
    const st = det.stages.vis;
    const ai = det.ai;
    return <div className="qs-note" style={{ padding: "14px 0" }}>{st && st !== "done" ? (ai && (ai.tier === "p1" || ai.tier === "off")
      ? t(AI_REASON[ai.reason] || "画面还在识别中，请稍后再看") : t("画面还在识别中，请稍后再看")) : t("这个素材没能识别画面内容")}</div>;
  }
  return (
    <div className="qk-ml-s-vis">
      {(v.desc || v.desc_en) && <div className="desc">{descOf(v)}</div>}
      {!!v.frames && <div className="qs-note">{tf("看了 {n} 张代表帧", { n: v.frames })}</div>}
      {v.tags.length ? <div className="tags">{v.tags.map((d) => (
        <div key={String(d.value)} className="tag"><b>{tagLabel(String(d.value))}</b><small>{[whyText(d), confLabel(d.conf)].filter(Boolean).join(" · ")}</small></div>
      ))}</div> : <div className="qs-note">{t("没有对上固定标签里的内容")}</div>}
      <div className="qs-note">{t("画面识别只在本机做，不上传到云端；不识别人脸，也不会写出人名。")}</div>
    </div>
  );
}

function SpeechView({ det, it, demo, q, at, setAt }: { det: SiftDetail; it: LibItem; demo: boolean; q?: string; at: number | null; setAt: (t: number) => void }) {
  useLang();
  const sp = det.speech;
  const list = useRef<HTMLDivElement>(null);
  const segs = sp?.segs || [];
  const cur = at == null ? -1 : segs.findIndex((s) => at >= s.s - 0.05 && at < s.e);
  useEffect(() => {
    if (cur < 0 || !list.current) return;
    const el = list.current.querySelector<HTMLElement>(`[data-i="${cur}"]`);
    if (el) list.current.scrollTop = Math.max(0, el.offsetTop - list.current.offsetTop - 40);
  }, [cur]);
  if (!sp) {
    const st = det.stages.asr;
    const ai = det.ai;
    return <div className="qs-note" style={{ padding: "14px 0" }}>{!st ? t("这个素材没有声音")
      : st !== "done" ? (ai && (ai.tier === "p1" || ai.tier === "off") ? t(AI_REASON[ai.reason] || "讲话还在转写中，请稍后再看") : t("讲话还在转写中，请稍后再看"))
        : t("这个素材没能转写讲话")}</div>;
  }
  if (sp.state !== "done") return <div className="qs-note" style={{ padding: "14px 0" }}>{sp.state === "none" ? t("这个素材没有声音") : t("没有听到讲话")}</div>;
  return (
    <div className="qk-ml-s-sp">
      <Seek it={it} det={det} demo={demo} at={at} />
      <div className="lst" ref={list}>
        {segs.map((s, i) => (
          <button key={i} data-i={i} type="button" className={`row${i === cur ? " on" : ""}`} onClick={() => setAt(s.s)}>
            <b>{tc(s.s)}</b><span>{hl(td(s.t), q)}</span>
          </button>
        ))}
      </div>
      <div className="qs-note">{t("讲话转写只在本机做，不上传到云端。点一句就跳到那个时间点。")}</div>
    </div>
  );
}

function hl(text: string, q?: string): ReactNode {
  const k = (q || "").trim();
  if (!k) return text;
  const i = text.toLowerCase().indexOf(k.toLowerCase());
  if (i < 0) return text;
  return <>{text.slice(0, i)}<mark>{text.slice(i, i + k.length)}</mark>{text.slice(i + k.length)}</>;
}

// 跳到时间点：小文件直接放（原文件带鉴权取成 blob）；大文件只看那一刻的画面
function Seek({ it, det, demo, at }: { it: LibItem; det: SiftDetail; demo: boolean; at: number | null }) {
  useLang();
  const media = useRef<HTMLVideoElement & HTMLAudioElement>(null);
  const [blob, setBlob] = useState("");
  const play = !demo && hasBackend() ? det.play_url || "" : "";
  useEffect(() => {
    if (!play) { setBlob(""); return; }
    let alive = true;
    contentFileUrl(play).then((x) => { if (alive) setBlob(x); }).catch(() => { if (alive) setBlob(""); });
    return () => { alive = false; };
  }, [play]);
  useEffect(() => {
    const el = media.current;
    if (!el || at == null) return;
    try { el.currentTime = at; void el.play().catch(() => { /* 浏览器拦自动播放：停在那一刻 */ }); } catch { /* ignore */ }
  }, [at, blob]);
  const frame = useMemo(() => (it.kind === "video" && at != null && !blob
    ? (demo || !hasBackend() ? it.src || "" : mediaLibraryApi.framePath(it.draft_id, it.media_id, at)) : ""), [it, at, blob, demo]);
  if (blob) {
    return it.kind === "audio" ? <audio ref={media} src={blob} controls className="qk-ml-s-audio" />
      : <video ref={media} src={blob} controls playsInline className="qk-ml-s-video" />;
  }
  if (it.kind !== "video") return null;
  return at == null ? <div className="qk-ml-s-frame empty">{t("点下面任意一句，看那一刻的画面")}</div>
    : <div className="qk-ml-s-frame"><span className="box"><Pic path={frame} /><span className="tm">{tc(at)}</span></span></div>;
}

// ── 重复分组：按组显示，挑保留哪个（只标不删）─────────────────────────────────
export function DupGroups({ groups, demo, toast, onChanged, onOpen }: {
  groups: DupGroup[]; demo: boolean; toast: Toast; onChanged: (g?: DupGroup[]) => void; onOpen: (m: DupMember) => void;
}) {
  useLang();
  const pc = P();
  if (!groups.length) return <div className="qs-note" style={{ padding: "18px 0" }}>{t("没有发现重复的素材")}</div>;
  const act = async (g: DupGroup, m: DupMember, value: string, ok: string) => {
    if (demo || !hasBackend()) { onChanged(demoDupMark(groups, g, m, value)); toast(t("演示模式 · 已在本页记住")); return; }
    try {
      await mediaLibraryApi.mark(m.draft_id, m.media_id, { kind: "dup", value, shot: m.shot ?? null });
      toast(ok); onChanged();
    } catch (e: any) { toast(td(e?.detail || "") || t("没改上，请稍后再试")); }
  };
  return (
    <div className="qk-ml-s-dups">
      <div className="qs-note">{t("只标记、不删除：每组默认保留画质最好的一个，可以改；不是重复的点「不是重复」。")}</div>
      {groups.map((g, i) => (
        <section key={g.id} className="qk-ml-s-dg">
          <div className="hd"><b>{tf("第 {n} 组", { n: i + 1 })}</b>
            <span>{t(DUP_RULE[g.rule] || g.rule)} · {confLabel(g.conf)}{g.manual ? ` · ${t("已手动选定保留")}` : ""}</span></div>
          <div className="row">
            {g.members.map((m) => (
              <div key={m.key} className={`mb${m.keeper ? " keep" : ""}`}>
                <button type="button" className="pv" onClick={() => onOpen(m)} aria-label={m.label || ""}>
                  <Pic path={m.src || m.thumb_url || itemThumb(m.draft_id, m.media_id)} ratio="16 / 10" />
                  {m.keeper && <span className="kp">{t("保留")}</span>}
                </button>
                <div className="nm">{m.label || t("素材")}</div>
                <small>{[m.draft_title ? td(m.draft_title) : "", m.shot ? `${tf("第 {n} 段", { n: m.shot })} ${tc(m.in)}–${tc(m.out)}` : "",
                  m.w && m.h ? `${m.w}×${m.h}` : ""].filter(Boolean).join(" · ")}{m.asset_waste ? `${pc.o}${t("废片")}${pc.e}` : ""}</small>
                <div className="ac">
                  {!m.keeper && <QsBtn sm onClick={() => act(g, m, "keep", t("已改为保留这个"))}>{t("保留这个")}</QsBtn>}
                  <QsLink onClick={() => act(g, m, "not_dup", t("已标为不是重复"))}>{t("不是重复")}</QsLink>
                </div>
              </div>
            ))}
          </div>
        </section>
      ))}
    </div>
  );
}

// ── 演示数据（行业中性）────────────────────────────────────────────────────
const demoDur = (it: LibItem) => Number(it.dur || 6);
export const DEMO_SIFT: Record<string, SiftSum> = {
  m_demo0000a4: { state: "ok", waste: [], shots: 3, bad_shots: 1, tags: ["product", "hands", "closeup"], desc: "桌面上双手拆开一个白色包装盒", desc_en: "Two hands open a white package on a table", speech: true, lang: "Chinese" },
  m_demo0000a5: { state: "ok", waste: [], shots: 1, bad_shots: 0, tags: ["product", "closeup"], desc: "白色包装盒放在浅色桌面上的特写", desc_en: "Close-up of a white box on a light table", speech: false },
  m_demo0000d2: { state: "ok", waste: [], shots: 2, bad_shots: 0, tags: ["warehouse", "person", "hands"], desc: "仓库里有人把商品装进纸箱", desc_en: "Someone packs goods into a carton in a warehouse", speech: true, lang: "Chinese" },
  m_demo0000f3: { state: "ok", waste: [], shots: 1, bad_shots: 0, tags: ["aerial", "outdoor", "wide"], desc: "无人机俯拍的街区与远山", desc_en: "Aerial view of a street block and hills", speech: false },
  m_demo0000f4: { state: "ok", waste: [], shots: 2, bad_shots: 0, tags: ["store", "product"], desc: "门店货架上摆着几款收纳盒", desc_en: "Storage boxes on a store shelf", speech: true, lang: "Chinese" },
  m_demo0000d3: { state: "ok", waste: [], shots: 1, bad_shots: 0, tags: ["warehouse", "hands", "closeup"], desc: "慢动作：胶带封箱的特写", desc_en: "Slow motion close-up of taping a box", speech: false },
  m_demo0000a8: { state: "ok", waste: [{ value: "pocket", conf: "medium", rule: "W6", sec: 2.1 }], shots: 1, bad_shots: 1, tags: [], desc: "", speech: false },
  m_demo0000a6: { state: "ok", waste: [], shots: 0, bad_shots: 0, tags: [], speech: true, lang: "Chinese" },
  m_demo0000a1: { state: "ok", waste: [], shots: 0, bad_shots: 0, tags: ["product", "closeup"], desc: "圆形产品摆在浅绿色背景前", desc_en: "A round product in front of a pale green background", speech: false,
    dup: { groups: 1, extra: 0, ids: ["dg1"] } },
  m_demo0000a7: { state: "ok", waste: [], shots: 0, bad_shots: 0, tags: ["product", "closeup"], desc: "圆形产品摆在浅绿色背景前", desc_en: "A round product in front of a pale green background", speech: false,
    dup: { groups: 1, extra: 1, ids: ["dg1"] } },
  m_demo0000b4: { state: "ok", waste: [], shots: 2, bad_shots: 0, tags: ["screen", "text"], desc: "电脑屏幕上的活动报名页面", desc_en: "An event sign-up page on a computer screen", speech: true, lang: "Chinese" },
  m_demo0000f5: { state: "pending", stages: { p1: "todo", vis: "todo", asr: "todo" }, waste: [], shots: 0, bad_shots: 0, tags: [] },
};
const DEMO_SEGS: Record<string, Seg[]> = {
  m_demo0000a4: [{ s: 0.4, e: 3.2, t: "今天给大家看一下新到的收纳盒" }, { s: 3.2, e: 6.1, t: "打开以后里面有三个分隔层" }, { s: 6.1, e: 8.4, t: "盖子是磁吸的，单手就能打开" }],
  m_demo0000d2: [{ s: 1.0, e: 6.5, t: "我们每天下午四点前下单的当天发货" }, { s: 6.5, e: 12.0, t: "每一箱都会先称重再封箱" }, { s: 12.0, e: 20.4, t: "打包好的放到这边等快递来取" }],
  m_demo0000f4: [{ s: 0.5, e: 5.0, t: "门店这一排是新到的收纳系列" }, { s: 5.0, e: 13.2, t: "大号的放衣服，小号的放桌面杂物" }],
  m_demo0000a6: [{ s: 0.2, e: 9.8, t: "这期视频我们讲一下收纳盒的三种用法" }, { s: 9.8, e: 21.0, t: "第一种放在衣柜里分层放衣服" }, { s: 21.0, e: 31.0, t: "第二种放在桌面上收小物件" }],
  m_demo0000b4: [{ s: 0.6, e: 6.0, t: "周末店庆在线上也可以报名" }, { s: 6.0, e: 12.0, t: "填好手机号就会收到到店提醒" }],
};
export function demoQueryMatch(it: LibItem, q: string, mode: string): Hit[] {
  const k = q.trim().toLowerCase();
  const s = DEMO_SIFT[it.media_id];
  if (!k || !s) return [];
  const out: Hit[] = [];
  if (mode !== "speech") {
    for (const tg of s.tags) {
      const names = [TAG_LB[tg], t(TAG_LB[tg] || ""), tg].map((x) => String(x || "").toLowerCase());
      if (names.some((n) => n && (n.includes(k) || k.includes(n)))) out.push({ type: "tag", tag: tg, conf: "high" });
    }
    const d = `${s.desc || ""} ${s.desc_en || ""}`.toLowerCase();
    if (!out.length && d.includes(k)) out.push({ type: "desc", text: descOf(s) });
  }
  if (mode !== "visual") {
    for (const g of DEMO_SEGS[it.media_id] || []) if (g.t.toLowerCase().includes(k) || td(g.t).toLowerCase().includes(k)) out.push({ type: "speech", t: g.s, e: g.e, text: g.t });
  }
  return out;
}
function demoShots(it: LibItem, n: number): ShotV[] {
  const d = demoDur(it);
  const s = DEMO_SIFT[it.media_id];
  const out: ShotV[] = [];
  for (let i = 0; i < n; i++) {
    const a = +(d * i / n).toFixed(2);
    const b = +(d * (i + 1) / n).toFixed(2);
    const bad = it.media_id === "m_demo0000a4" && i === 0;
    out.push({ n: i + 1, in: a, out: b, exact: true, cut: i ? "C1" : "", rep: (a + b) / 2, thumb_url: null, src: it.src,
      flags: bad ? [{ value: "covered_head", conf: "low", rule: "W5", pct: 86 }] : [], auto_flags: [], cleared: false,
      tags: bad ? [] : (s?.tags || []).slice(0, 2), desc: bad ? "" : (s?.desc || "") });
  }
  if (it.media_id === "m_demo0000a8") out[0].flags = [{ value: "black", conf: "high", rule: "W1", pct: 97 }];
  return out;
}
function demoDetail(it: LibItem): SiftDetail {
  const s = DEMO_SIFT[it.media_id] || { state: "ok", waste: [], shots: 0, bad_shots: 0, tags: [] };
  const vid = it.kind === "video";
  const shots = vid ? demoShots(it, Math.max(1, s.shots || 1)) : [];
  const segs = DEMO_SEGS[it.media_id] || [];
  const pend = s.state === "pending";
  return { item: it, shots: pend ? [] : shots, waste: { auto: s.waste, effective: s.waste, cleared: false },
    vis: pend || !(vid || it.kind === "image") ? null : { tags: s.tags.map((k, i) => ({ value: k, conf: i ? "medium" : "high", rule: i ? "V2" : "V1", shots: i ? [1] : [1, 2] })),
      desc: s.desc || "", desc_en: s.desc_en || "", frames: Math.min(3, Math.max(1, s.shots || 1)) },
    speech: pend || !(vid || it.kind === "audio") ? null : { state: segs.length ? "done" : "silent", lang: "Chinese", segs },
    stages: s.stages || (vid ? { p1: "done", vis: "done", asr: "done" } : it.kind === "image" ? { p1: "done", vis: "done" } : { p1: "done", asr: "done" }),
    play_url: null, duration: it.dur, ai: { tier: "full", reason: "ok" } };
}
function demoMark(d: SiftDetail, b: { kind: string; value: string; shot?: number | null }): SiftDetail {
  if (b.kind !== "waste") return d;
  if (b.shot) {
    return { ...d, shots: d.shots.map((s) => (s.n !== b.shot ? s : b.value === "auto" ? { ...s, flags: s.auto_flags.length ? s.auto_flags : s.flags, cleared: false }
      : { ...s, auto_flags: s.flags, flags: [], cleared: true })) };
  }
  return { ...d, waste: b.value === "auto" ? { ...d.waste, effective: d.waste.auto, cleared: false } : { ...d.waste, effective: [], cleared: true } };
}
export function demoDupGroups(items: LibItem[]): DupGroup[] {
  const a = items.find((x) => x.media_id === "m_demo0000a1");
  const b = items.find((x) => x.media_id === "m_demo0000a7");
  if (!a || !b) return [];
  const mem = (x: LibItem, keeper: boolean): DupMember => ({ key: `${x.draft_id}:${x.media_id}`, draft_id: x.draft_id, media_id: x.media_id, shot: null,
    label: x.label, draft_title: x.draft_title, kind: "image", w: x.w, h: x.h, keeper, src: x.src });
  return [{ id: "dg1", rule: "D2", conf: "high", dist: 2, keeper: `${a.draft_id}:${a.media_id}`, members: [mem(a, true), mem(b, false)] }];
}
function demoDupMark(groups: DupGroup[], g: DupGroup, m: DupMember, value: string): DupGroup[] {
  if (value === "not_dup") {
    return groups.map((x) => (x.id !== g.id ? x : { ...x, members: x.members.filter((y) => y.key !== m.key) })).filter((x) => x.members.length > 1);
  }
  return groups.map((x) => (x.id !== g.id ? x : { ...x, keeper: m.key, manual: true, members: x.members.map((y) => ({ ...y, keeper: y.key === m.key })) }));
}
