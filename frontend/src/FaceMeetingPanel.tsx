// 「助手与自动化 › 线下面谈」。后端 poc_pharma/face_meeting_api.py（shared/face_meeting）。手机上点「开始录音」（或选一
// 段录好的录音）→ 上传 → 后台分人转写、整理纪要、建跟进待办；客户情况只给「建议」：点「更新客户资料」出确认卡，确认后才
// 写（与对话里同一道权限）。原始录音整理完就删，只留文字。
import { useCallback, useEffect, useRef, useState } from "react";
import { bizApi } from "./bizApi";
import { t, td, useLang } from "./i18n";
import { uiConfirm } from "./confirm";
import AiNote from "./AiNote";
import { LoadFail, loadErrMsg } from "./panelState";
import { QsBtn, QsCard, QsFold, QsPill, QsRow, QsSkelRow } from "./SysUI";
import { ConfirmCardBox, type SysCard } from "./bizKit";
import type { PanelProps } from "./BizHub";

type Item = { id: number; status: string; title: string; customer: string; summary: string; todos: number; error: string; created_at: string };
type Todo = { id: number; status: string; text: string; customer: string; due: string };
const ST: Record<string, [string, "ok" | "off" | "bad" | "acc"]> = {
  processing: ["整理中", "acc"], ready: ["已整理", "ok"], failed: ["没整理出来", "bad"],
};
const FIELD_CN: Record<string, string> = {
  decision_maker: "决策人", cooperation_stage: "合作阶段", pain_points: "核心痛点", category_pref: "品类偏好",
  price_sensitivity: "价格敏感度", profile_notes: "画像备注",
};
const DEMO_ITEMS: Item[] = [{ id: 1, status: "ready", title: "样品与交期沟通", customer: "Maple Retail", summary: "客户关心交货周期，希望下周收到样品。",
  todos: 2, error: "", created_at: new Date().toISOString() }];

export default function FaceMeetingPanel({ demo, notify }: PanelProps) {
  useLang();
  const [d, setD] = useState<any>(null);
  const [ls, setLs] = useState<"loading" | "ok" | "old" | "err">(demo ? "ok" : "loading");
  const [err, setErr] = useState("");
  const [todos, setTodos] = useState<Todo[]>([]);
  const [open, setOpen] = useState<number | null>(null);
  const [customer, setCustomer] = useState("");
  const [busy, setBusy] = useState(false);
  const [rec, setRec] = useState<MediaRecorder | null>(null);
  const chunks = useRef<Blob[]>([]);
  const fileIn = useRef<HTMLInputElement>(null);
  // 录音中切走页签 / 离开页面＝组件卸载——原来麦克风一直开着、录音也丢了。卸载时：停录音（触发 onstop → 照常上传整理，录到
  // 的不丢）+ 立刻关掉麦克风音轨。客户名用 ref（录音开始后再填的也带上）。
  const recRef = useRef<MediaRecorder | null>(null);
  const streamRef = useRef<MediaStream | null>(null);
  const customerRef = useRef("");
  customerRef.current = customer;
  useEffect(() => () => {
    const r = recRef.current;
    if (r && r.state !== "inactive") {
      try { r.stop(); notify(t("录音已停止，正在上传整理（离开了线下面谈页面）")); } catch { /* 已经停了 */ }
    }
    streamRef.current?.getTracks().forEach((tr) => { try { tr.stop(); } catch { /* 忽略 */ } });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const load = useCallback(async () => {
    if (demo) { setD({ enabled: true, items: DEMO_ITEMS, keep_days: 180 }); setTodos([{ id: 1, status: "open", text: "寄样品", customer: "Maple Retail", due: "" }]); setLs("ok"); return; }
    try {
      const [m, td2] = await Promise.all([bizApi.meetings(), bizApi.todos()]);
      setD(m); setTodos(td2?.items || []); setLs("ok");
    } catch (e: any) { setD(null); setLs(e?.status === 404 ? "old" : "err"); setErr(loadErrMsg(e)); }
  }, [demo]);
  useEffect(() => { void load(); }, [load]);
  const items: Item[] = d?.items || [];
  const anyBusy = items.some((x) => x.status === "processing");
  useEffect(() => {   // 有在整理的就每 5 秒刷一次
    if (!anyBusy || demo) return;
    const h = setInterval(() => { void load(); }, 5000);
    return () => clearInterval(h);
  }, [anyBusy, demo, load]);

  const upload = async (blob: Blob, name: string) => {
    if (demo) { notify(t("演示模式下不会真的执行")); return; }
    setBusy(true);
    try { await bizApi.meetingUpload(blob, name, customerRef.current.trim(), ""); notify(t("已上传，正在整理")); setCustomer(""); await load(); }
    catch (e: any) { notify(td(String(e?.detail || "")) || t("上传失败，请稍后再试")); }
    finally { setBusy(false); }
  };
  const startRec = async () => {
    if (!navigator.mediaDevices?.getUserMedia || typeof MediaRecorder === "undefined") { notify(t("这个浏览器不能直接录音，请选一段录好的录音上传")); return; }
    if (!(await uiConfirm(t("录音前请先征得对方同意。开始录音？")))) return;
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      streamRef.current = stream;
      const r = new MediaRecorder(stream);
      chunks.current = [];
      r.ondataavailable = (e) => { if (e.data.size) chunks.current.push(e.data); };
      r.onstop = () => {
        stream.getTracks().forEach((tr) => tr.stop());
        streamRef.current = null; recRef.current = null;
        const type = r.mimeType || "audio/webm";
        if (chunks.current.length) void upload(new Blob(chunks.current, { type }), `meeting.${type.includes("mp4") ? "m4a" : "webm"}`);
        setRec(null);
      };
      r.start(1000); recRef.current = r; setRec(r);
    } catch { notify(t("没能打开麦克风，请检查权限")); }
  };

  return (<>
    <QsCard title={t("线下面谈")} sub={t("录下面谈，自动分人整理纪要、建跟进待办；原始录音整理完就删除，只留文字")}>
      {ls === "loading" ? [0, 1].map((i) => <QsSkelRow key={i} i={i} />)
        : ls === "old" ? <div className="qs-note">{t("需要升级服务端后才能使用线下面谈记录")}</div>
        : ls === "err" ? <LoadFail msg={err} onRetry={() => { setLs("loading"); void load(); }} color="var(--qs-warn)" />
        : !d?.enabled ? <div className="qs-note">{t("线下面谈记录功能已关闭（老板可在「助手与自动化」页打开）")}</div>
        : <>
          <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center", marginBottom: 8 }}>
            <input className="qs-input" style={{ flex: "1 1 180px" }} value={customer} maxLength={100} placeholder={t("客户名（可不填）")}
              onChange={(e) => setCustomer(e.target.value)} />
            {rec ? <QsBtn kind="danger" onClick={() => rec.stop()}>{t("停止并上传")}</QsBtn>
              : <QsBtn kind="pri" disabled={busy} onClick={startRec}>{t("开始录音")}</QsBtn>}
            <QsBtn disabled={busy || !!rec} onClick={() => fileIn.current?.click()}>{t("选录音文件")}</QsBtn>
            <input ref={fileIn} type="file" accept="audio/*,video/*" hidden
              onChange={(e) => { const f = e.target.files?.[0]; e.target.value = ""; if (f) void upload(f, f.name); }} />
          </div>
          <div className="qs-note">{t("录音前请先征得对方同意。")} {t("转写原文保留")} {d?.keep_days || 180} {t("天，之后只留纪要。")}</div>
          {!items.length ? <div className="qs-note">{t("还没有面谈记录。")}</div>
            : items.map((it, i) => (
              <QsRow key={it.id} i={i} first={i === 0} title={it.title || t("线下面谈")} go onClick={() => setOpen(open === it.id ? null : it.id)}
                tag={<>{" "}<QsPill tone={(ST[it.status] || ST.failed)[1]}>{t((ST[it.status] || ST.failed)[0])}</QsPill></>}
                desc={[it.customer, it.status === "failed" ? td(it.error) : td(it.summary).slice(0, 80)].filter(Boolean).join(" · ")}>
                {open === it.id && it.status !== "processing" && <MeetingDetail id={it.id} demo={demo} notify={notify} onChanged={load} />}
              </QsRow>))}
        </>}
    </QsCard>
    {ls === "ok" && d?.enabled && (
      <QsCard title={t("我的跟进待办")}>
        {!todos.length ? <div className="qs-note">{t("没有没做完的待办。")}</div>
          : todos.map((x, i) => (
            <QsRow key={x.id} i={i} first={i === 0} title={td(x.text)} desc={[x.customer, x.due].filter(Boolean).join(" · ")}
              right={<QsBtn sm onClick={async () => {
                if (demo) { notify(t("演示模式下不会真的执行")); return; }
                try { await bizApi.todoDone(x.id); await load(); } catch (e: any) { notify(td(String(e?.detail || "")) || t("操作没成功，请稍后再试")); }
              }}>{t("完成")}</QsBtn>} />))}
      </QsCard>)}
  </>);
}

function MeetingDetail({ id, demo, notify, onChanged }: { id: number; demo?: boolean; notify: (m: string) => void; onChanged: () => void }) {
  useLang();
  const [m, setM] = useState<any>(null);
  const [ls, setLs] = useState<"loading" | "ok" | "err">("loading");
  const [names, setNames] = useState<Record<string, string>>({});
  const [cust, setCust] = useState("");
  const [fields, setFields] = useState<Record<string, string>>({});
  const [card, setCard] = useState<SysCard | null>(null);
  const [busy, setBusy] = useState(false);
  const load = useCallback(async () => {
    if (demo) {
      const v = { notes: { summary: "客户关心交货周期，希望下周收到样品。", by_speaker: [{ speaker: "说话人2", points: ["关心交货周期"] }],
        customer: { name: "Maple Retail", suggest: { pain_points: "交货周期长" } }, todos: [{ text: "寄样品", due: "" }], issues: [] },
        speakers: ["说话人1", "说话人2"], names: {}, segments: [] };
      setM(v); setCust("Maple Retail"); setFields({ pain_points: "交货周期长" }); setLs("ok"); return;
    }
    try {
      const v: any = await bizApi.meeting(id);
      setM(v); setNames(v?.names || {}); setCust(v?.notes?.customer?.name || v?.customer || "");
      setFields(v?.notes?.customer?.suggest || {}); setLs("ok");
    } catch { setLs("err"); }
  }, [id, demo]);
  useEffect(() => { void load(); }, [load]);
  if (ls === "loading") return <QsSkelRow />;
  if (ls === "err" || !m) return <LoadFail onRetry={() => { setLs("loading"); void load(); }} />;
  const notes = m.notes || {};
  const nm = (s: string) => names[s] || s;
  const act = async (fn: () => Promise<any>, after?: (r: any) => void) => {
    if (demo) { notify(t("演示模式下不会真的执行")); return; }
    if (busy) return;
    setBusy(true);
    try { const r = await fn(); after?.(r); } catch (e: any) { notify(td(String(e?.detail || "")) || t("操作没成功，请稍后再试")); }
    finally { setBusy(false); }
  };
  return (
    <div style={{ display: "grid", gap: 10, marginTop: 8 }} onClick={(e) => e.stopPropagation()}>
      {notes.summary && <div style={{ fontSize: 14 }}>{td(notes.summary)}</div>}
      {(notes.by_speaker || []).map((b: any, i: number) => (
        <div key={i} style={{ fontSize: 13 }}><b>{td(nm(b.speaker))}</b>：{(b.points || []).map((p: string) => td(p)).join("；")}</div>))}
      {!!(notes.todos || []).length && <div style={{ fontSize: 13 }}><b>{t("待办")}</b>：{notes.todos.map((x: any) => td(x.text)).join("；")}</div>}
      {!!(notes.issues || []).length && <div style={{ fontSize: 13 }}><b>{t("会上提到的问题")}</b>：{notes.issues.map((x: string) => td(x)).join("；")}</div>}
      {m.flagged && <div className="qs-note">{t("录音里有像指令的话，已当作普通内容处理")}</div>}
      {notes.summary && <AiNote color="var(--qs-ink3)" style={{ textAlign: "left" }} />}
      <div style={{ display: "grid", gap: 6 }}>
        <b style={{ fontSize: 13 }}>{t("说话人是谁")}</b>
        <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
          {(m.speakers || []).map((s: string) => (
            <input key={s} className="qs-input" style={{ width: 140 }} placeholder={td(s)} value={names[s] || ""} maxLength={20}
              onChange={(e) => setNames({ ...names, [s]: e.target.value })} />))}
          <QsBtn sm disabled={busy} onClick={() => act(async () => { await bizApi.meetingSpeakers(id, names); return bizApi.meetingResummarize(id); },
            () => { notify(t("已重新整理")); void load(); onChanged(); })}>{t("保存并重新整理")}</QsBtn>
        </div>
      </div>
      <div style={{ display: "grid", gap: 6 }}>
        <b style={{ fontSize: 13 }}>{t("客户资料（建议，确认后才写入）")}</b>
        <input className="qs-input" value={cust} maxLength={100} placeholder={t("客户名")} onChange={(e) => setCust(e.target.value)} />
        {Object.keys(FIELD_CN).map((k) => (
          <label key={k} style={{ display: "grid", gridTemplateColumns: "90px 1fr", gap: 8, alignItems: "center", fontSize: 13 }}>
            <span>{t(FIELD_CN[k])}</span>
            <input className="qs-input" value={fields[k] || ""} maxLength={300} onChange={(e) => setFields({ ...fields, [k]: e.target.value })} />
          </label>))}
        {card ? <ConfirmCardBox card={card} notify={notify} onDone={() => setCard(null)} />
          : <div><QsBtn sm kind="pri" disabled={busy || !cust.trim()} onClick={() => act(() => bizApi.meetingProposeProfile(id, cust, fields),
            (r) => setCard(r?.card || null))}>{t("更新客户资料")}</QsBtn></div>}
      </div>
      {!!(m.segments || []).length && (
        <QsFold label={t("分人转写原文")}>
          <div style={{ display: "grid", gap: 4, fontSize: 13, maxHeight: 320, overflowY: "auto" }}>
            {m.segments.map((s: any, i: number) => <div key={i}><b>{td(s.speaker_name)}</b>：{s.text}</div>)}
          </div>
        </QsFold>)}
      {m.segments_pruned && <div className="qs-note">{t("转写原文已过保留期删除，只留纪要。")}</div>}
      <div><QsBtn sm kind="danger" disabled={busy} onClick={async () => {
        if (!(await uiConfirm(t("删除这条面谈记录？纪要和转写一起删除，待办保留。")))) return;
        await act(() => bizApi.meetingDelete(id), () => onChanged());
      }}>{t("删除")}</QsBtn></div>
    </div>
  );
}
