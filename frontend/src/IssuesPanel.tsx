// 「助手与自动化 › 会议问题」。后端 poc_pharma/meeting_issues_api.py（shared/meeting_issues）。会上提到的问题自动合并计
// 次：反复出现、标了解决又出现的排最前；老板 / 经理派负责人、标解决；员工只看派给自己的。问题来自线下面谈纪要（自动）、
// 贴一份会议记录（AI 挑出没解决的问题·按积分）、或手动加。
import { useCallback, useEffect, useState } from "react";
import { bizApi } from "./bizApi";
import { t, td, useLang, tn } from "./i18n";
import { uiConfirm, uiConfirmNote } from "./confirm";
import { LoadFail, loadErrMsg } from "./panelState";
import { QsBtn, QsCard, QsPill, QsRow, QsSkelRow } from "./SysUI";
import type { PanelProps } from "./BizHub";

type Issue = { id: number; status: string; text: string; count: number; last_at: string; resolution: string; owner_uid: number | null;
  owner: string; occurrences: Array<{ at: string; source: string }> };
const ST: Record<string, [string, "ok" | "acc" | "bad" | "off"]> = { open: ["未解决", "acc"], recurring: ["解决后又出现", "bad"], resolved: ["已解决", "ok"] };
const DEMO: Issue[] = [{ id: 1, status: "recurring", text: "仓库发货太慢，客户投诉", count: 4, last_at: new Date().toISOString(), resolution: "换了快递公司",
  owner_uid: 5, owner: "Olivia Hayes", occurrences: [{ at: new Date().toISOString(), source: "周会" }] }];

export default function IssuesPanel({ demo, notify }: PanelProps) {
  useLang();
  const [d, setD] = useState<any>(null);
  const [ls, setLs] = useState<"loading" | "ok" | "old" | "err">(demo ? "ok" : "loading");
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  const [text, setText] = useState("");
  const [notes, setNotes] = useState({ title: "", text: "" });
  const load = useCallback(async () => {
    if (demo) { setD({ enabled: true, items: DEMO, can_manage: true, is_boss: true, members: [{ user_id: 5, name: "Olivia Hayes" }] }); setLs("ok"); return; }
    try { setD(await bizApi.issues()); setLs("ok"); }
    catch (e: any) { setD(null); setLs(e?.status === 404 ? "old" : "err"); setErr(loadErrMsg(e)); }
  }, [demo]);
  useEffect(() => { void load(); }, [load]);
  const act = async (fn: () => Promise<any>, ok?: string, after?: (r: any) => void) => {
    if (demo) { notify(t("演示模式下不会真的执行")); return; }
    if (busy) return;
    setBusy(true);
    try { const r = await fn(); if (ok) notify(t(ok)); after?.(r); await load(); }
    catch (e: any) { notify(td(String(e?.detail || "")) || t("操作没成功，请稍后再试")); }
    finally { setBusy(false); }
  };
  const items: Issue[] = d?.items || [];
  return (<>
    <QsCard title={t("会议问题")} sub={t("会上反复提到的问题有没有解决：同一个问题自动合并计次，解决了又出现会提醒")}>
      {ls === "loading" ? [0, 1].map((i) => <QsSkelRow key={i} i={i} />)
        : ls === "old" ? <div className="qs-note">{t("需要升级服务端后才能使用会议问题跟踪")}</div>
        : ls === "err" ? <LoadFail msg={err} onRetry={() => { setLs("loading"); void load(); }} color="var(--qs-warn)" />
        : !d?.enabled ? <div className="qs-note">{t("会议问题跟踪功能已关闭（老板可在「助手与自动化」页打开）")}</div>
        : !items.length ? <div className="qs-note">{d?.can_manage ? t("还没有记下的问题。") : t("没有派给你的问题。")}</div>
        : items.map((x, i) => (
          <QsRow key={x.id} i={i} first={i === 0} title={td(x.text)}
            tag={<>{" "}<QsPill tone={(ST[x.status] || ST.open)[1]}>{t((ST[x.status] || ST.open)[0])}</QsPill>{" "}<QsPill tone="off">{tn(x.count, "次")}</QsPill></>}
            desc={[x.owner ? `${t("负责人")}：${x.owner}` : t("还没派负责人"), x.occurrences.length ? `${t("最近")}：${td(x.occurrences[x.occurrences.length - 1].source)}` : ""].filter(Boolean).join(" · ")}
            why={x.resolution ? `${t("怎么解决的")}：${td(x.resolution)}` : undefined}
            right={<span style={{ display: "inline-flex", gap: 6, flexWrap: "wrap" }}>
              {d?.can_manage && (d?.members || []).length > 0 && (
                <select className="qs-input" value={x.owner_uid ?? ""} aria-label={t("派给")}
                  onChange={(e) => { const v = Number(e.target.value); if (v) void act(() => bizApi.issueAssign(x.id, v), "已派出"); }}>
                  <option value="">{t("派给…")}</option>
                  {(d.members as Array<{ user_id: number; name: string }>).map((m) => <option key={m.user_id} value={m.user_id}>{m.name}</option>)}
                </select>)}
              {x.status !== "resolved"
                ? <QsBtn sm kind="pri" disabled={busy} onClick={async () => {
                    const n = await uiConfirmNote(t("标为已解决？写一句怎么解决的"), t("怎么解决的（可不填）"));
                    if (n !== null) await act(() => bizApi.issueResolve(x.id, n), "已标解决");
                  }}>{t("标解决")}</QsBtn>
                : <QsBtn sm disabled={busy} onClick={() => act(() => bizApi.issueReopen(x.id), "已重新打开")}>{t("重新打开")}</QsBtn>}
              {d?.is_boss && <QsBtn sm kind="danger" disabled={busy} onClick={async () => { if (await uiConfirm(t("删除这个问题？"))) await act(() => bizApi.issueDelete(x.id)); }}>{t("删除")}</QsBtn>}
            </span>} />))}
    </QsCard>
    {ls === "ok" && d?.enabled && d?.can_manage && (
      <QsCard title={t("记下问题")}>
        <div style={{ display: "grid", gap: 10 }}>
          <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
            <input className="qs-input" style={{ flex: "1 1 220px" }} maxLength={200} placeholder={t("手动加一条问题")} value={text} onChange={(e) => setText(e.target.value)} />
            <QsBtn disabled={busy || !text.trim()} onClick={() => act(() => bizApi.issueAdd(text), "已记下", () => setText(""))}>{t("加")}</QsBtn>
          </div>
          <input className="qs-input" maxLength={120} placeholder={t("会议名（例如：周一例会）")} value={notes.title} onChange={(e) => setNotes({ ...notes, title: e.target.value })} />
          <textarea className="qs-input" style={{ height: 110, padding: 10 }} maxLength={60000} placeholder={t("把会议记录贴在这里，AI 同事会挑出还没解决的问题")}
            value={notes.text} onChange={(e) => setNotes({ ...notes, text: e.target.value })} />
          <div><QsBtn kind="pri" disabled={busy || !notes.text.trim()} onClick={() => act(() => bizApi.issuesFromNotes(notes.title, notes.text), "",
            (r) => { notify(`${t("挑出")} ${r?.count ?? 0} ${t("个问题")}`); setNotes({ title: "", text: "" }); })}>{t("挑出问题")}</QsBtn></div>
        </div>
      </QsCard>)}
  </>);
}
