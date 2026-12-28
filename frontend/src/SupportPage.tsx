// 帮助与工单——2.0 外壳「系统 → 帮助与工单」，人人可用。工单：把问题提给服务方、看到回复、继续回复或确认解决；提交人看自
// 己的，老板看全公司的（后端按角色定）。意见反馈（设置里）是单向的；需要服务方回复和跟进的用工单。隐私同意见反馈：只发
// 你写的标题和内容，不带账号信息、聊天记录和文件。读不到分三态（404 / 后端说 outdated＝需要升级服务端；其它＝LoadFail；
// 读到才显示）。
import { useCallback, useEffect, useState } from "react";
import { commerceApi } from "./commerceApi";
import { t, td, tf, useLang } from "./i18n";
import { LoadFail, loadErrMsg } from "./panelState";
import { QsBtn, QsCard, QsPill, QsRow } from "./SysUI";
import { uiConfirm } from "./confirm";
import { useCommunity } from "./edition";   // 社区版没有工单（只留内置帮助）
import HelpCenter from "./HelpCenter";   // 常见问题与操作视频
import { markSupportOff } from "./supportGate";


const CATS: Array<[string, string]> = [["problem", "使用问题"], ["billing", "积分与付费"], ["account", "账号与权限"],
  ["feature", "功能建议"], ["ai_answer", "AI 回答不准"], ["other", "其他"]];
const PRIS: Array<[string, string]> = [["normal", "普通"], ["high", "着急"], ["urgent", "非常着急"]];
const ST_TONE: Record<string, "ok" | "off" | "acc" | "bad"> = { open: "acc", in_progress: "acc", waiting_customer: "bad", resolved: "ok", closed: "off" };
const field = { width: "100%", boxSizing: "border-box" as const, padding: "9px 12px", borderRadius: 10, border: "1px solid var(--qs-line2)",
  background: "#fff", color: "var(--qs-ink)", fontSize: 13.5, fontFamily: "inherit", outline: "none" };

export default function SupportPage({ demo, narrow, notify }: { demo?: boolean; narrow?: boolean; notify?: (s: string) => void }) {
  useLang();
  const [tab, setTab] = useState<"help" | "tickets">("help");
  const community = useCommunity();
  return (
    <div className={`qs qs-page${narrow ? " qs-one" : ""}`}>
      <section className="qs-hero qs-in" aria-label={t("帮助与工单")}>
        <div className="qs-hero-main">
          <div style={{ minWidth: 0 }}>
            <div className="qs-hero-tt">{t("帮助与工单")}</div>
            <div className="qs-hero-sub">{community ? t("常见问题和操作说明") : t("先查常见问题和操作视频；没找到答案就提一张工单，服务方会在这里回复你。")}</div>
          </div>
        </div>
        {!community && <div className="qs-hero-side" style={{ display: "flex", gap: 6 }}>
          <QsBtn kind={tab === "help" ? "pri" : undefined} sm onClick={() => setTab("help")}>{t("常见问题")}</QsBtn>
          <QsBtn kind={tab === "tickets" ? "pri" : undefined} sm onClick={() => setTab("tickets")}>{t("我的工单")}</QsBtn>
        </div>}
      </section>
      {tab === "help" || community ? <HelpCenter demo={demo} onAsk={community ? undefined : () => setTab("tickets")} /> : <TicketsPanel demo={demo} notify={notify} />}
    </div>
  );
}

function TicketsPanel({ demo, notify }: { demo?: boolean; notify?: (s: string) => void }) {
  useLang();
  const [data, setData] = useState<any>(null);
  const [fail, setFail] = useState<string | null>(null);
  const [outdated, setOutdated] = useState(false);
  const [off, setOff] = useState("");
  const [open, setOpen] = useState<string | null>(null);
  const [form, setForm] = useState<{ title: string; text: string; category: string; priority: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");

  const load = useCallback(async () => {
    if (demo) { setData({ tickets: [{ ref: "T7K2M9QX3P", title: "导出报表没反应", status: "waiting_customer", status_text: "等你回复", updated_at: "2026-11-14T10:20:00", waiting_you: true }], scope: "all" }); return; }
    try { const r = await commerceApi.ticketList(); if (r.outdated) setOutdated(true); setData(r); setFail(null); }
    catch (e: any) { if (e?.status === 404) setOutdated(true); else if (e?.status === 403) { setOff(String(e?.detail || "")); markSupportOff(); } else setFail(loadErrMsg(e)); }   // 已关闭 → 侧栏收起入口
  }, [demo]);
  useEffect(() => { void load(); }, [load]);

  const submit = async () => {
    if (!form || busy) return;
    if (!form.title.trim() || !form.text.trim()) { setErr(t("标题和问题描述都要写")); return; }
    setBusy(true); setErr("");
    try { const r = await commerceApi.ticketCreate(form); notify?.(tf("工单 {x} 已提交，服务方回复后会显示在这里", { x: r.ref })); setForm(null); void load(); }
    catch (e: any) { setErr(e?.detail ? td(e.detail) : t("提交没成功，请稍后再试")); }
    finally { setBusy(false); }
  };

  if (outdated) return <QsCard><div className="qs-note">{t("需要升级服务端后才能使用工单")}</div></QsCard>;
  if (off) return <QsCard><div className="qs-note">{td(off)}</div></QsCard>;
  if (fail !== null) return <QsCard><LoadFail msg={fail} onRetry={() => { setFail(null); void load(); }} color="var(--qs-warn)" /></QsCard>;
  const rows: any[] = data?.tickets || [];
  return (<>
    <QsCard title={data?.scope === "all" ? t("全公司的工单") : t("我提交的工单")}
      action={!form && <QsBtn kind="pri" sm onClick={() => setForm({ title: "", text: "", category: "problem", priority: "normal" })}>{t("提交工单")}</QsBtn>}>
      {form && (
        <div style={{ padding: "4px 0 12px", borderBottom: "1px solid var(--qs-line)", marginBottom: 8 }}>
          <input style={{ ...field, marginBottom: 8 }} value={form.title} onChange={(e) => setForm({ ...form, title: e.target.value })} maxLength={120} placeholder={t("一句话说清是什么问题")} />
          <div style={{ display: "flex", gap: 8, marginBottom: 8, flexWrap: "wrap" }}>
            <select style={{ ...field, width: "auto" }} value={form.category} onChange={(e) => setForm({ ...form, category: e.target.value })} aria-label={t("类别")}>
              {CATS.map(([k, l]) => <option key={k} value={k}>{t(l)}</option>)}</select>
            <select style={{ ...field, width: "auto" }} value={form.priority} onChange={(e) => setForm({ ...form, priority: e.target.value })} aria-label={t("紧急程度")}>
              {PRIS.map(([k, l]) => <option key={k} value={k}>{t(l)}</option>)}</select>
          </div>
          <textarea style={{ ...field, minHeight: 110, resize: "vertical" }} value={form.text} onChange={(e) => setForm({ ...form, text: e.target.value })} maxLength={2000}
            placeholder={t("在哪一页、点了什么、看到什么提示（不用写客户资料）")} />
          <div className="qs-note">{t("请勿填写客户资料、手机号等个人信息。工单会发给 Lucia 服务方，只发你写的标题和内容，不带账号信息、聊天记录和文件。")}</div>
          {err && <div role="alert" style={{ color: "var(--qs-warn)" }}>{err}</div>}
          <div style={{ display: "flex", gap: 8, marginTop: 6 }}>
            <QsBtn kind="pri" disabled={busy} onClick={submit}>{busy ? t("提交中…") : t("提交")}</QsBtn>
            <QsBtn onClick={() => { setForm(null); setErr(""); }}>{t("取消")}</QsBtn>
          </div>
        </div>
      )}
      {!data ? <div className="qs-note">{t("正在载入…")}</div>
        : !rows.length ? <div className="qs-note" style={{ padding: "12px 0" }}>{t("还没有工单。遇到问题可以先看「常见问题」，没解决再提工单。")}</div>
        : rows.map((r, i) => (
          <QsRow key={r.ref} i={i} first={i === 0} onClick={() => setOpen(open === r.ref ? null : r.ref)}
            title={td(String(r.title || ""))}
            desc={[r.ref, String(r.updated_at || "").slice(0, 16).replace("T", " ")].filter(Boolean).join(" · ")}
            right={<QsPill tone={ST_TONE[r.status] || "off"}>{t(String(r.status_text || r.status))}</QsPill>}>
            {open === r.ref && <TicketThread demo={demo} ref0={r.ref} onChanged={load} notify={notify} />}
          </QsRow>))}
    </QsCard>
  </>);
}

function TicketThread({ ref0, demo, onChanged, notify }: { ref0: string; demo?: boolean; onChanged: () => void; notify?: (s: string) => void }) {
  useLang();
  const [t0, setT0] = useState<any>(null);
  const [fail, setFail] = useState<string | null>(null);
  const [reply, setReply] = useState("");
  const [busy, setBusy] = useState(false);
  const load = useCallback(async () => {
    if (demo) { setT0({ ref: ref0, status: "waiting_customer", messages: [{ side: "customer", text: "导出报表点了没反应", at: "2026-11-14T09:00:00" }, { side: "vendor", text: "请刷新页面后再试一次，如果还不行告诉我们是哪一页。", at: "2026-11-14T10:20:00" }] }); return; }
    try { setT0(await commerceApi.ticketGet(ref0)); setFail(null); } catch (e: any) { setFail(loadErrMsg(e)); }
  }, [demo, ref0]);
  useEffect(() => { void load(); }, [load]);
  const send = async () => {
    if (!reply.trim() || busy || demo) return;
    setBusy(true);
    try { await commerceApi.ticketReply(ref0, reply.trim()); setReply(""); void load(); onChanged(); }
    catch (e: any) { notify?.(e?.detail ? td(e.detail) : t("没发出去，请稍后再试")); }
    finally { setBusy(false); }
  };
  const close = async (solved: boolean) => {
    if (demo) return;
    if (!(await uiConfirm(solved ? t("确认问题已经解决、关闭这张工单？") : t("问题没解决也要关闭这张工单？服务方会收到提醒。")))) return;
    try { await commerceApi.ticketClose(ref0, solved); void load(); onChanged(); }
    catch (e: any) { notify?.(e?.detail ? td(e.detail) : t("没关成，请稍后再试")); }
  };
  if (fail !== null) return <LoadFail msg={fail} onRetry={() => { setFail(null); void load(); }} color="var(--qs-warn)" />;
  if (!t0) return <div className="qs-note">{t("正在载入…")}</div>;
  const who: Record<string, string> = { customer: "我方", vendor: "Lucia 服务方", system: "系统" };
  return (
    <div onClick={(e) => e.stopPropagation()} style={{ padding: "8px 0 4px" }}>
      {(t0.messages || []).map((m: any, i: number) => (
        <div key={i} style={{ margin: "6px 0", padding: "8px 10px", borderRadius: 10, background: m.side === "vendor" ? "var(--qs-acc-soft)" : "var(--qs-off-soft)" }}>
          <div style={{ fontSize: 12, color: "var(--qs-ink3)", marginBottom: 3 }}>{t(who[m.side] || m.side)} · {String(m.at || "").slice(0, 16).replace("T", " ")}</div>
          <div style={{ whiteSpace: "pre-wrap", fontSize: 13.5 }}>{m.side === "system" ? td(String(m.text || "")) : String(m.text || "")}</div>
        </div>))}
      {t0.status !== "closed" ? (<>
        <textarea style={{ ...field, minHeight: 70, marginTop: 6 }} value={reply} onChange={(e) => setReply(e.target.value)} maxLength={2000} placeholder={t("继续补充或回复服务方")} />
        <div style={{ display: "flex", gap: 8, marginTop: 6, flexWrap: "wrap" }}>
          <QsBtn kind="pri" sm disabled={busy || !reply.trim()} onClick={send}>{t("回复")}</QsBtn>
          <QsBtn sm onClick={() => close(true)}>{t("问题已解决，关闭")}</QsBtn>
          <QsBtn sm onClick={() => close(false)}>{t("没解决，但要关闭")}</QsBtn>
        </div>
      </>) : <div className="qs-note">{t("这张工单已经关闭；还有问题请新开一张。")}</div>}
    </div>
  );
}
