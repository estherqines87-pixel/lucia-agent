// 对话剪辑路 A v1（专业视频）——内容中心成片区的「剪辑描述」：镜头 / 入出点 / 字幕 / 速度 / 转场。直接点改 = 在对话里让
// 同事改的同一份数据（后端 shared/video_edit·固定编辑操作 OPS·GET/POST /api/content/drafts/{id}/edit）。两步：草稿预览
// （低清·只给自己看效果·不能发布）→ 看过没问题出终版（带看过预览的那一版的版本号，期间被改过后端 409）。版本：每次改动
// = 一版（版本号只增不减）·撤回上一步 / 回到某一版。按钮显隐以后端剪辑视图为准（can_final / can_preview / can_undo）。
// 正在等老板确认（审批中）的稿子，在这里点改 / 撤回先弹确认框（项目统一的 uiConfirm）——确定后才带 confirm_withdraw 发出；
// 后端没带确认一律 409 先问（不写库不撤单）——界面以为不是审批中、其实刚被提交了，也会在这里补问一次。预览「已过期」两种：
// 剪辑改了 / 只是素材的色彩、帧率或镜头设置变了（stale_reason=media·后端按素材识别合并结果核对）。审美（项目界面规矩）：
// 一层卡片里的细分隔线行（不另起卡中卡）·输入框是瓷面凹槽（.qk-cc-in）·紫只给主按钮·鼠标经过只轻微高亮、绝不弹东西·不加
// 吉祥物 / 颗粒 / 发光圈；客户可见面不出现模型名与内部计量。
import { useEffect, useMemo, useState, type ReactNode } from "react";
import { contentApi, type ContentEditBody } from "./api";
import { uiConfirm } from "./confirm";
import { getLang, t, td, tf, tKnown, useLang } from "./i18n";
import { QsBtn, QsPill } from "./SysUI";
import { PxMeter } from "./PixelKit";
import "./videoedit.css";

// ── 类型（以后端 shared/video_edit.view 为准）──────────────────────────────────
export type EditShot = { n: number; sid: string; media_id: string; kind: string; label: string; dur: number; at: number;
  lines: string[]; transition: string; in?: number; out?: number; speed?: number; src_dur?: number | null; thumb?: string | null };
export type EditHist = { rev: number; ops: string[]; by: string; at: string };
export type EditView = {
  draft_id: number; rev: number; materialized: boolean; status: string; shots: EditShot[]; total: number;
  aspect: string; res: string; quality: string; mbps: number | null; music: string; end_card: { title?: string; subtitle?: string } | null;
  preview: { state: string; fresh: boolean; stale_reason?: string; rev?: number | null; duration?: number | null; error?: string; progress?: number; url?: string | null; cover_url?: string | null };
  final: { state: string }; history: EditHist[]; current: { ops: string[]; by: string; at: string };
  can_undo: boolean; can_final: boolean; can_preview: boolean;
  unused_media: Array<{ media_id: string; kind: string; label: string }>;
  limits?: { min_dur: number; max_dur: number; max_shots: number; speed: [number, number]; line_max: number; line_min_sec: number };
};
type Hint = { shot: number; rule?: string; label?: string; snippet?: string };
type Op = Record<string, any>;
type DraftLike = { id: number; status: string; updated_at?: string | null; media?: Array<{ id: string; kind: string; label?: string; dur?: number | null }>;
  video?: { render?: RenderWait & { mode?: string; error?: string }; edit_rev?: number;
    preview?: { url?: string | null; cover_url?: string | null; duration?: number | null; rev?: number | null; fresh?: boolean } | null; spec?: any } };

// （审计 G-Y7）：本机出片的三种等待态——界面如实说「在谁的电脑上出 / 在等谁的电脑回来 / 原片在谁的电脑上、请打开应用端」
// （中文原文 = 后端 local_render.MSG 的 on_desktop / wait_offline / wait_no_agent·英/马在词典·锁
// test_v1025_audit_g_batch9）。不是这三种（服务器自己在出 / 等员工确认）→ ""，调用方照常显示进度或确认按钮。
export type RenderWait = { state?: string; where?: string | null; wait_reason?: string | null; progress?: number;
  agent_label?: string; holder_label?: string; prev_label?: string };
export function renderWaitLine(r: RenderWait | null | undefined): string {
  if (!r || r.state !== "running") return "";
  const who = (s?: string) => (s || "").trim() || t("同事");
  if (r.where === "desktop") return `${tf("正在 {x} 的电脑上出片", { x: who(r.agent_label) })} · ${Math.round(Number(r.progress || 0))}%`;
  if (r.where !== "wait") return "";
  if (r.wait_reason === "offline") return tf("正在等 {x} 的电脑重新上线，过一会儿会自动改派", { x: who(r.prev_label) });
  if (r.wait_reason === "no_agent") return tf("原片在 {x} 的电脑上：请打开 Lucia 应用端，打开后会自动接着出片", { x: who(r.holder_label) });
  return "";
}

// 操作名 / 转场名（与后端 OP_LABELS / TRANSITION_LABELS 同一份中文原文·英/马译文在词典里）
const OP_ZH: Record<string, string> = {
  add_shot: "加镜头", remove_shot: "删镜头", move_shot: "调顺序", replace_media: "换素材", trim: "剪掉头尾", set_in_out: "改入出点",
  set_duration: "改时长", set_caption: "改字幕", set_speed: "变速", set_transition: "改转场", set_aspect: "改画幅", set_output: "改清晰度和码率",
  set_fps: "改帧率", set_format: "改成片设置", render_settings: "改成片设置", remove_media: "删素材", undo: "撤回上一步", revert: "回到之前的版本", start: "开始剪辑",
};
const TR_ZH: Record<string, string> = { dissolve: "溶解", cut: "硬切", fade_black: "黑场过渡" };
// 审批中的稿子改之前问的那一句（与后端 shared/video_edit.MSG["needs_confirm"] 逐字一致·锁 test_v1020_chatedit_confirm）
export const PENDING_ASK = "这条正在等老板确认，改了要重新确认，确定改吗？";
const isPendingAsk = (e: any): boolean => e?.status === 409 && String(e?.detail || "") === PENDING_ASK;
const SPEEDS = [0.25, 0.5, 0.75, 1, 1.25, 1.5, 2, 3, 4];

const sec = (x?: number | null): string => (x == null ? "" : `${Number(x.toFixed(2))}`);
const secTxt = (x?: number | null): string => (x == null ? "" : tf("{x} 秒", { x: sec(x) }));
const opsTxt = (ops: string[]): string => (ops || []).map((o) => t(OP_ZH[o] || o)).join(getSep());
function getSep(): string { return getLang() === "zh" ? "、" : ", "; }
function hm(iso?: string): string {
  if (!iso) return "";
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? "" : `${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")} ${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`;
}

// 一个数字输入：失焦 / 回车才提交（打字时不发请求）；值没变不提交
function NumIn({ v, onCommit, disabled, step = 0.1, label, min, max }: {
  v?: number | null; onCommit: (x: number) => void; disabled?: boolean; step?: number; label: string; min?: number; max?: number;
}) {
  const [s, setS] = useState(sec(v));
  useEffect(() => { setS(sec(v)); }, [v]);
  const commit = () => {
    const x = Number(s);
    if (s.trim() === "" || !Number.isFinite(x)) { setS(sec(v)); return; }
    if (v != null && Math.abs(x - v) < 0.005) return;
    onCommit(x);
  };
  return (
    <label className="qk-ve-num"><span>{label}</span>
      <input className="qk-cc-in" inputMode="decimal" type="number" step={step} min={min} max={max} value={s} disabled={disabled}
        aria-label={label} onChange={(e) => setS(e.target.value)} onBlur={commit} onKeyDown={(e) => { if (e.key === "Enter") (e.target as HTMLInputElement).blur(); }} />
      <small>{t("秒")}</small>
    </label>
  );
}

// 一个镜头的字幕：一行一条（按镜头时长依次出现）·失焦提交
function LinesIn({ lines, onCommit, disabled, max }: { lines: string[]; onCommit: (text: string) => void; disabled?: boolean; max: number }) {
  const [s, setS] = useState(lines.join("\n"));
  useEffect(() => { setS(lines.join("\n")); }, [lines.join("\n")]);   // eslint-disable-line react-hooks/exhaustive-deps
  const over = s.split("\n").some((l) => l.trim().length > max);
  return (
    <div className="qk-ve-cap">
      <textarea className="qk-cc-in" rows={Math.max(1, Math.min(4, s.split("\n").length))} value={s} disabled={disabled}
        placeholder={t("字幕：一行一条，依次出现；不填就不出字幕")} aria-label={t("字幕")}
        onChange={(e) => setS(e.target.value)} onBlur={() => { if (s !== lines.join("\n")) onCommit(s); }} />
      {over && <span className="qk-cc-note">{tf("一行字幕最多 {n} 个字，请分成几行", { n: max })}</span>}
    </div>
  );
}

// ── 主组件 ──────────────────────────────────────────────────────────────────
export default function VideoEditPanel({ d, demo, toast, canEdit, ensureSaved, apply, confirmChange, formatBody, settingsLocked,
  renderThumb, renderPlayer }: {
  d: DraftLike | null; demo: boolean; toast: (m: string) => void; canEdit: boolean;
  ensureSaved: (confirmed?: boolean) => Promise<any>; apply: (nd: any) => void; confirmChange: (msg?: string) => Promise<boolean>;
  formatBody: () => Record<string, any>; settingsLocked?: boolean;
  renderThumb: (mediaId: string) => ReactNode; renderPlayer: (p: { mp4?: string | null; cover?: string | null; dur?: number | null; aspect?: string }) => ReactNode;
}) {
  useLang();
  const [ed, setEd] = useState<EditView | null>(null);
  const [busy, setBusy] = useState("");
  const [err, setErr] = useState("");
  const [hints, setHints] = useState<Hint[]>([]);
  const [addId, setAddId] = useState("");
  const rs = d?.video?.render;
  const renderKey = `${d?.id}|${d?.updated_at}|${rs?.state}|${rs?.mode}|${d?.video?.edit_rev}`;

  // 读剪辑描述：打开 / 草稿有更新（成片进度、对话里改了、别的标签页改了）时重读——GET 不写库
  useEffect(() => {
    if (!d) { setEd(null); return; }
    if (demo) { setEd((x) => (x && x.draft_id === d.id ? demoSync(x, d) : demoEdit(d))); return; }
    let alive = true;
    contentApi.getEdit(d.id).then((r: any) => { if (alive && r?.edit) { setEd(r.edit); setErr(""); } })
      .catch((e: any) => { if (alive) setErr(td(e?.detail || "") || t("剪辑描述读取失败，请稍后再试")); });
    return () => { alive = false; };
  }, [renderKey, demo]);   // eslint-disable-line react-hooks/exhaustive-deps

  const editable = canEdit && !!ed && !["published", "partially_published"].includes(d?.status || "") && !(rs && (rs.state === "queued" || rs.state === "running") && rs.mode !== "preview");
  const lim = ed?.limits || { min_dur: 1, max_dur: 20, max_shots: 30, speed: [0.25, 4] as [number, number], line_max: 120, line_min_sec: 0.5 };
  const visual = useMemo(() => (d?.media || []).filter((m) => m.kind === "image" || m.kind === "video"), [d?.media]);

  const fail = (e: any, fb: string) => { const m = td(e?.detail || "") || fb; toast(m); };
  // 一组固定编辑操作 = 一版（带读到的版本号：期间别人改过 → 409，重读后再改）
  const send = async (ops: Op[], opt: { preview?: boolean; quiet?: boolean } = {}): Promise<EditView | null> => {
    if (!d || !ed || busy) return null;
    const capOps = ops.some((o) => o.op === "set_caption");
    const pend = d.status === "pending";   // 正在等老板确认：先问（确定后才带 confirm_withdraw）
    if (!(await (pend ? uiConfirm(t(PENDING_ASK)) : confirmChange()))) return null;
    const cur = await ensureSaved(true); if (!cur) return null;
    if (demo) {
      try {
        const nx = demoApply(ed, ops); setEd(opt.preview ? demoPreview(nx) : nx); if (capOps) setHints(demoHints(nx, ed));
        if (pend && nx !== ed) apply({ ...cur, status: "draft", approval_id: null });   // 演示：与后端一致——改了就回草稿、审批撤回
        return nx;
      }
      catch (e: any) { toast(td(e?.message || "") || t("没改成，请刷新后再试")); return null; }
    }
    setBusy(opt.preview ? "preview" : "edit");
    try {
      const body: ContentEditBody = { ops: ops as any, base_rev: ed.rev, preview: !!opt.preview, confirm_withdraw: pend };   // 审批中且已在确认框点了确定 = true
      let r: any;
      try { r = await contentApi.edit(cur.id, body); }
      catch (e0: any) {   // 打开时还不是审批中、刚被提交了：后端先问——问一次，确定再发
        if (pend || !isPendingAsk(e0)) throw e0;
        if (!(await uiConfirm(t(PENDING_ASK)))) return null;
        r = await contentApi.edit(cur.id, { ...body, confirm_withdraw: true });
      }
      setEd(r.edit); apply(r.draft);
      if (capOps) setHints(Array.isArray(r.hints) ? r.hints : []);   // 只在改了字幕时换提醒（改别的不把还没改掉的那句提醒冲掉）
      if (!opt.quiet && r.changed === false && !opt.preview) toast(t("剪辑描述没有变化"));
      if (opt.preview && !r.preview_queued && r.preview_error) toast(td(r.preview_error));
      return r.edit as EditView;
    } catch (e: any) {
      fail(e, t("没改成，请刷新后再试"));
      if (e?.status === 409) { try { const g: any = await contentApi.getEdit(cur.id); if (g?.edit) setEd(g.edit); } catch { /* 下一拍再读 */ } }
      return null;
    } finally { setBusy(""); }
  };
  const op1 = (o: Op) => send([o]);

  // 草稿预览：成片设置面板里改了的先一并存成这一版（set_format·没变就不起新版本），再排一次低清预览
  const preview = async () => {
    if (!d || !ed) return;
    await send([{ op: "set_format", format: formatBody() }], { preview: true, quiet: true });
  };
  // 出终版：带上看过预览的那一版的版本号（后端核对：有当前这一版的预览、期间没被改过）
  const final = async () => {
    if (!d || !ed) return;
    if (demo) { setEd(demoFinal(ed)); toast(t("演示模式 · 终版已在后台制作")); return; }
    setBusy("final");
    try { const r: any = await contentApi.editRender(d.id, { mode: "final", rev: ed.rev }); setEd(r.edit); apply(r.draft); toast(t("终版在后台制作，做好后这里会自动更新")); }
    catch (e: any) { fail(e, t("没能开始出终版，请稍后再试")); } finally { setBusy(""); }
  };
  const undo = async (toRev?: number) => {
    if (!d || !ed) return;
    const pend = d.status === "pending";
    if (pend ? !(await uiConfirm(t(PENDING_ASK))) : !(await confirmChange(toRev == null ? undefined : tf("回到第 {n} 版？之后的修改会收起来。", { n: toRev })))) return;
    if (demo) { const nx = demoUndo(ed, toRev); if (nx) { setEd(nx); if (pend) apply({ ...d, status: "draft", approval_id: null }); } return; }
    setBusy("undo");
    const ub = { base_rev: ed.rev, ...(toRev != null ? { to_rev: toRev } : {}), confirm_withdraw: pend };
    try {
      let r: any;
      try { r = await contentApi.editUndo(d.id, ub); }
      catch (e0: any) {
        if (pend || !isPendingAsk(e0)) throw e0;
        if (!(await uiConfirm(t(PENDING_ASK)))) return;
        r = await contentApi.editUndo(d.id, { ...ub, confirm_withdraw: true });
      }
      setEd(r.edit); apply(r.draft); toast(t("已撤回"));
    }
    catch (e: any) { fail(e, t("没撤回成功，请刷新后再试")); } finally { setBusy(""); }
  };

  if (!d || (!ed && !err)) return null;
  if (!ed) return <div className="qk-ve"><div className="qs-row-why">{err}</div></div>;
  const pv = ed.preview;
  const pvBusy = pv.state === "queued" || pv.state === "running";
  const finBusy = ed.final.state === "queued" || ed.final.state === "running";
  const pvUrl = demo ? (pv.state === "done" ? "demo:preview" : null) : (pv.url || d.video?.preview?.url || null);

  return (
    <div className="qk-ve" aria-label={t("剪辑描述")}>
      <div className="qk-ve-hd">
        <b>{t("剪辑描述")}</b>
        <QsPill tone={ed.materialized ? "acc" : "off"}>{ed.rev ? tf("第 {n} 版", { n: ed.rev }) : t("还没改过")}</QsPill>
        <span className="qk-ve-tot">{tf("{n} 个镜头", { n: ed.shots.length })} · {secTxt(ed.total)}</span>
      </div>
      <div className="qk-cc-sub qk-ve-tip">{t("镜头、入点出点、字幕、速度、转场都可以在这里直接改；在对话里跟同事说一句也行，两边改的是同一份。")}</div>

      <ol className="qk-ve-shots">
        {ed.shots.map((s) => (
          <li key={s.sid} className="qk-ve-shot">
            <div className="qk-ve-l1">
              <span className="qk-ve-n">{s.n}</span>
              <span className="qk-ve-th">{renderThumb(s.media_id)}</span>
              <span className="qk-ve-nm">
                <b>{s.label}</b>
                <small>{s.kind === "video" ? t("视频") : t("图片")} · {tf("从第 {x} 秒起", { x: sec(s.at) })} · {secTxt(s.dur)}{s.kind === "video" && s.speed && s.speed !== 1 ? ` · ${tf("{x} 倍速", { x: sec(s.speed) })}` : ""}</small>
              </span>
              {editable && (
                <span className="qk-ve-acts">
                  <button type="button" className="qk-ve-ib" aria-label={t("往前挪")} disabled={!!busy || s.n === 1} onClick={() => op1({ op: "move_shot", shot: s.n, to: s.n - 1 })}>↑</button>
                  <button type="button" className="qk-ve-ib" aria-label={t("往后挪")} disabled={!!busy || s.n === ed.shots.length} onClick={() => op1({ op: "move_shot", shot: s.n, to: s.n + 1 })}>↓</button>
                  <button type="button" className="qk-ve-ib" aria-label={t("删掉这个镜头")} disabled={!!busy || ed.shots.length <= 1} onClick={() => op1({ op: "remove_shot", shot: s.n })}>×</button>
                </span>
              )}
            </div>
            <div className="qk-ve-l2">
              {s.kind === "video" ? (
                <>
                  <NumIn label={t("入点")} v={s.in} disabled={!editable || !!busy} min={0} onCommit={(x) => op1({ op: "set_in_out", shot: s.n, in_sec: x })} />
                  <NumIn label={t("出点")} v={s.out} disabled={!editable || !!busy} min={0} max={s.src_dur ?? undefined} onCommit={(x) => op1({ op: "set_in_out", shot: s.n, out_sec: x })} />
                  <label className="qk-ve-num"><span>{t("速度")}</span>
                    <select className="qk-cc-in" value={String(s.speed ?? 1)} disabled={!editable || !!busy} aria-label={t("速度")}
                      onChange={(e) => op1({ op: "set_speed", shot: s.n, speed: Number(e.target.value) })}>
                      {(SPEEDS.includes(s.speed ?? 1) ? SPEEDS : [...SPEEDS, s.speed ?? 1].sort((a, b) => a - b)).map((x) => <option key={x} value={String(x)}>{tf("{x} 倍", { x: sec(x) })}</option>)}
                    </select></label>
                  {s.src_dur != null && <span className="qk-cc-note">{tf("素材共 {x} 秒", { x: sec(s.src_dur) })}</span>}
                </>
              ) : (
                <NumIn label={t("时长")} v={s.dur} disabled={!editable || !!busy} min={lim.min_dur} max={lim.max_dur} onCommit={(x) => op1({ op: "set_duration", shot: s.n, seconds: x })} />
              )}
              {s.n > 1 && (
                <label className="qk-ve-num"><span>{t("转场")}</span>
                  <select className="qk-cc-in" value={s.transition || "dissolve"} disabled={!editable || !!busy} aria-label={t("转场")}
                    onChange={(e) => op1({ op: "set_transition", shot: s.n, transition: e.target.value })}>
                    {Object.keys(TR_ZH).map((k) => <option key={k} value={k}>{t(TR_ZH[k])}</option>)}
                  </select></label>
              )}
            </div>
            <LinesIn lines={s.lines} max={lim.line_max} disabled={!editable || !!busy} onCommit={(text) => op1({ op: "set_caption", shot: s.n, text })} />
          </li>
        ))}
      </ol>

      {editable && visual.length > 0 && ed.shots.length < lim.max_shots && (
        <div className="qk-ve-add">
          <select className="qk-cc-in" value={addId} onChange={(e) => setAddId(e.target.value)} aria-label={t("加一个镜头")}>
            <option value="">{t("从这条内容的素材里加一个镜头…")}</option>
            {visual.map((m) => <option key={m.id} value={m.id}>{(m.label || m.id) + (ed.unused_media.some((u) => u.media_id === m.id) ? "" : ` · ${t("已用过")}`)}</option>)}
          </select>
          <QsBtn sm disabled={!addId || !!busy} onClick={async () => { if (await send([{ op: "add_shot", media_id: addId }])) setAddId(""); }}>{t("加入")}</QsBtn>
        </div>
      )}

      {hints.length > 0 && (
        <div className="qk-cc-hits">
          {hints.map((h, i) => (
            <div key={i} className="qk-cc-hit amber"><span className="meta">{tf("第 {n} 个镜头的字幕", { n: h.shot })}</span><b>{td(h.label || "")}</b>
              {h.snippet ? <span className="snip">{h.snippet}</span> : null}
              <span className="det">{t("提交发布前的检查会拦下这一句，请改一下")}</span></div>
          ))}
        </div>
      )}

      {/* 两步：草稿预览 → 出终版 */}
      <div className="qk-ve-steps">
        <QsBtn kind={pv.fresh && pv.state === "done" ? undefined : "pri"} onClick={preview} disabled={!editable || !ed.can_preview || !!busy || pvBusy || !!settingsLocked}>
          {busy === "preview" ? t("处理中…") : t("草稿预览")}</QsBtn>
        <QsBtn kind={ed.can_final ? "pri" : undefined} onClick={final} disabled={!editable || !ed.can_final || !!busy}>
          {busy === "final" ? t("处理中…") : t("出终版")}</QsBtn>
        <span className="qk-cc-sub">
          {pvBusy ? (renderWaitLine(d.video?.render?.mode === "preview" ? d.video?.render : null) || t("草稿预览生成中，一般几十秒")) : finBusy ? t("终版生成中，做好后这里会自动更新")
            : pv.state === "done" && pv.fresh ? t("看过草稿预览没问题，再出终版")
            : pv.state === "stale" ? (pv.stale_reason === "media" ? `${t("预览已过期，请重新预览")} · ${t("素材的色彩、帧率或镜头设置有变化")}` : t("剪辑改过了，要重新出草稿预览"))
            : pv.state === "failed" ? (td(pv.error || "") || t("草稿预览没做出来，请稍后再试")) : t("先出草稿预览（低清，几十秒）看效果，再出终版")}
        </span>
      </div>
      {pvBusy && <div style={{ padding: "0 0 8px" }}><PxMeter frac={pv.state === "queued" ? 0.02 : Math.max(0.05, (pv.progress || 0) / 100)} /></div>}
      {pv.state === "done" && pv.fresh && (
        <div className="qk-ve-pv">
          {renderPlayer({ mp4: pvUrl, cover: demo ? null : (pv.cover_url || d.video?.preview?.cover_url || null), dur: pv.duration, aspect: ed.aspect })}
          <span className="qk-cc-note">{tf("草稿预览（低清）· 第 {n} 版 · 只给你看效果，不能拿去发布", { n: pv.rev ?? ed.rev })}</span>
        </div>
      )}

      {/* 版本：撤回上一步 / 回到某一版 */}
      <div className="qk-ve-ver">
        <div className="qk-ve-vhd">
          <b>{t("版本")}</b>
          {editable && <QsBtn sm onClick={() => undo()} disabled={!ed.can_undo || !!busy}>{busy === "undo" ? t("处理中…") : t("撤回上一步")}</QsBtn>}
        </div>
        <div className="qk-ve-vrow cur">
          <span className="k">{ed.rev ? tf("第 {n} 版", { n: ed.rev }) : t("原样")}</span>
          <span className="v">{ed.rev ? opsTxt(ed.current.ops) : t("还没改过")}{ed.current.by ? ` · ${td(ed.current.by)}` : ""}{ed.current.at ? ` · ${hm(ed.current.at)}` : ""}</span>
          <span className="qk-cc-note">{t("当前")}</span>
        </div>
        {ed.history.slice(0, 5).map((h) => (
          <div key={h.rev} className="qk-ve-vrow">
            <span className="k">{h.rev ? tf("第 {n} 版", { n: h.rev }) : t("原样")}</span>
            <span className="v">{h.rev ? opsTxt(h.ops) : t("还没改过时的样子")}{h.by ? ` · ${td(h.by)}` : ""}{h.at ? ` · ${hm(h.at)}` : ""}</span>
            {editable && <QsBtn sm onClick={() => undo(h.rev)} disabled={!!busy}>{t("回到这一版")}</QsBtn>}
          </div>
        ))}
      </div>
    </div>
  );
}

// ── 演示（未连后端·所有动作只改本地状态·行业中性）──────────────────────────────
const _demoSnaps = new Map<number, Map<number, { shots: EditShot[]; aspect: string }>>();   // 草稿 → 版本 → 那一版的样子（撤回用）
export function demoEdit(d: DraftLike): EditView {
  const vis = (d.media || []).filter((m) => m.kind === "image" || m.kind === "video");
  const lines = ["新到的收纳系列", "三种尺寸，叠放不占地方", "周末到店可以现场试一试"].map((x) => tKnown(x));   // E5-3：演示字幕跟界面语言（只查词典）
  let at = 0;
  const shots: EditShot[] = vis.slice(0, 4).map((m, i) => {
    const dur = m.kind === "video" ? Math.min(12, Number(m.dur || 5)) : 3;
    const s: EditShot = { n: i + 1, sid: `s${String(100000 + i)}`, media_id: m.id, kind: m.kind, label: m.label || m.id, dur, at,
      lines: lines[i] ? [lines[i]] : [], transition: i === 0 ? "" : "dissolve",
      ...(m.kind === "video" ? { in: 0, out: dur, speed: 1, src_dur: Number(m.dur || dur) } : {}) };
    at += dur;
    return s;
  });
  return { draft_id: d.id, rev: 0, materialized: false, status: d.status, shots, total: at, aspect: String(d.video?.spec?.aspect || "9:16"),
    res: "1080p", quality: "auto", mbps: null, music: "soft_keys", end_card: null,
    preview: { state: "none", fresh: false }, final: { state: "done" }, history: [], current: { ops: [], by: "", at: "" },
    can_undo: false, can_final: false, can_preview: true, unused_media: vis.slice(4).map((m) => ({ media_id: m.id, kind: m.kind, label: m.label || "" })) };
}
function demoSync(x: EditView, d: DraftLike): EditView { return { ...x, status: d.status }; }
function _renumber(shots: EditShot[]): EditShot[] {
  let at = 0;
  return shots.map((s, i) => { const o = { ...s, n: i + 1, at, transition: i === 0 ? "" : (s.transition || "dissolve") }; at += s.dur; return o; });
}
function _snap(ed: EditView): void {
  const m = _demoSnaps.get(ed.draft_id) || new Map();
  m.set(ed.rev, { shots: ed.shots.map((s) => ({ ...s, lines: [...s.lines] })), aspect: ed.aspect });
  _demoSnaps.set(ed.draft_id, m);
}
const _stale = (ed: EditView): EditView["preview"] => ({ ...ed.preview, fresh: false, state: ed.preview.state === "done" ? "stale" : ed.preview.state });
function demoApply(ed: EditView, ops: Op[]): EditView {
  const orig = ed.shots.map((s) => s.sid);
  let shots = ed.shots.map((s) => ({ ...s, lines: [...s.lines] }));
  let aspect = ed.aspect;
  const idx = (n: number) => { const sid = orig[n - 1]; const i = shots.findIndex((s) => s.sid === sid); if (i < 0) throw new Error(`没有第 ${n} 个镜头`); return i; };
  const used: string[] = [];
  for (const o of ops) {
    const k = String(o.op);
    if (k === "set_format") { if (o.format?.aspect && o.format.aspect !== aspect) { aspect = o.format.aspect; used.push(k); } continue; }
    used.push(k);
    if (k === "remove_shot") shots.splice(idx(o.shot), 1);
    else if (k === "move_shot") { const [s] = shots.splice(idx(o.shot), 1); shots.splice(Math.max(0, Math.min(shots.length, o.to - 1)), 0, s); }
    else if (k === "set_caption") shots[idx(o.shot)].lines = String(o.text || "").split("\n").map((x) => x.trim()).filter(Boolean);
    else if (k === "set_duration") shots[idx(o.shot)].dur = Number(o.seconds);
    else if (k === "set_transition") shots[idx(o.shot)].transition = String(o.transition);
    else if (k === "set_speed") { const s = shots[idx(o.shot)]; const span = s.dur * (s.speed || 1); s.speed = Number(o.speed); s.dur = span / s.speed; }
    else if (k === "set_in_out") {
      const s = shots[idx(o.shot)]; const a = o.in_sec ?? s.in ?? 0, b = o.out_sec ?? s.out ?? s.dur;
      if (b <= a) throw new Error(`第 ${o.shot} 个镜头的出点要在入点之后`);
      s.in = a; s.out = b; s.dur = (b - a) / (s.speed || 1);
    } else if (k === "add_shot") {
      shots.push({ n: 0, sid: `s${String(200000 + shots.length)}`, media_id: o.media_id, kind: "image", label: o.media_id, dur: 3, at: 0, lines: [], transition: "dissolve" });
    }
  }
  if (!used.length) return ed;
  _snap(ed);
  shots = _renumber(shots);
  const hist: EditHist[] = [{ rev: ed.rev, ops: ed.current.ops, by: ed.current.by, at: ed.current.at }, ...ed.history];
  return { ...ed, rev: ed.rev + 1, materialized: true, shots, aspect, total: shots.reduce((a, s) => a + s.dur, 0), preview: _stale(ed),
    final: { state: "stale" }, history: hist, current: { ops: used, by: "老板", at: new Date().toISOString() }, can_undo: true, can_final: false };
}
function demoPreview(ed: EditView): EditView { return { ...ed, preview: { state: "done", fresh: true, rev: ed.rev, duration: ed.total }, can_final: true }; }
function demoFinal(ed: EditView): EditView { return { ...ed, final: { state: "done" }, can_final: false }; }
function demoUndo(ed: EditView, toRev?: number): EditView | null {
  const k = toRev == null ? 0 : ed.history.findIndex((h) => h.rev === toRev);
  const h = ed.history[k];
  const snap = h ? _demoSnaps.get(ed.draft_id)?.get(h.rev) : undefined;
  if (!h || !snap) return null;
  return { ...ed, rev: ed.rev + 1, materialized: h.rev > 0, shots: snap.shots, aspect: snap.aspect, total: snap.shots.reduce((a, s) => a + s.dur, 0),
    history: ed.history.slice(k + 1), current: { ops: [toRev == null ? "undo" : "revert"], by: "老板", at: new Date().toISOString() },
    can_undo: ed.history.length > k + 1, preview: _stale(ed), can_final: false };
}
const _DEMO_BAD = ["全网最低", "最好的", "第一品牌", "100%", "零风险", "best in the world", "cheapest"];
function demoHints(nx: EditView, before: EditView): Hint[] {
  const old = new Map(before.shots.map((s) => [s.sid, s.lines.join("\n")]));
  const out: Hint[] = [];
  for (const s of nx.shots) {
    const txt = s.lines.join("\n");
    if (old.get(s.sid) === txt) continue;
    const w = _DEMO_BAD.find((x) => txt.toLowerCase().includes(x.toLowerCase()));
    if (w) out.push({ shot: s.n, rule: "absolute_claim", label: "绝对化用语", snippet: txt });
  }
  return out;
}
// ── 演示结束
