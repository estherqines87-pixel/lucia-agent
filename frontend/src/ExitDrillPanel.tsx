// 隔离与演练 ›「客户退订演练」（只老板）。删除预演：列出「如果退订，会删掉本公司哪些数据、各多少行」和「哪些按规定要留
// 着」——只读，不删任何东西。完整演练（真导出、真删除、核对删干净）只在演示企业上由服务方做；这里列出本公司的演练记录。
import { useCallback, useEffect, useState } from "react";
import { t, td, useLang } from "./i18n";
import { iso } from "./isolationApi";
import { groupByDay, hm, QsDay, toDate } from "./listKit";
import { LoadFail, loadErrMsg } from "./panelState";
import { QsBtn, QsCard, QsDot, QsRow, QsSkelRow } from "./SysUI";

export default function ExitDrillPanel({ demo, notify }: { demo?: boolean; notify: (m: string) => void }) {
  useLang();
  const [plan, setPlan] = useState<any>(null);
  const [busy, setBusy] = useState(false);
  const [runs, setRuns] = useState<any[]>([]);
  const [ls, setLs] = useState<"loading" | "ok" | "old" | "err">(demo ? "ok" : "loading");
  const [err, setErr] = useState("");
  const load = useCallback(async () => {
    if (demo) { setLs("ok"); return; }
    try { const r = await iso.drills("exit"); setRuns(r?.items || []); setLs("ok"); }
    catch (e: any) { setLs(e?.status === 404 ? "old" : "err"); setErr(loadErrMsg(e)); }
  }, [demo]);
  useEffect(() => { load(); }, [load]);
  const run = async () => {
    if (busy) return;
    if (demo) { notify(t("演示模式下不会真的执行")); return; }
    setBusy(true);
    try { setPlan(await iso.exitPlan()); void load(); }
    catch (e: any) { notify(td(String(e?.detail || "")) || t("操作没成功，请稍后再试")); }
    finally { setBusy(false); }
  };
  return (<>
    <QsCard title={t("客户退订演练")} sub={t("如果退订，会删掉哪些数据、哪些要按规定留着——这里只预演，不删任何东西")}>
      <div className="qs-note">{t("完整演练（真导出、真删除、核对删干净）由服务方在演示企业上做，不碰你们的真实数据。")}</div>
      <QsBtn kind="pri" disabled={busy} onClick={run}>{busy ? t("清点中…") : t("删除预演")}</QsBtn>
      {plan && <>
        <div className="qs-note" style={{ marginTop: 8 }}>{td(plan.note)}</div>
        <div className="qs-sec"><b>{`${t("会删除")} ${plan.rows} ${t("行数据")}`}</b></div>
        {(plan.plan || []).map((p: any, i: number) => <QsRow key={p.table} i={i} first={i === 0} lead={<QsDot state="wait" />} title={p.table} right={<span>{p.rows ?? "—"}</span>} />)}
        <div className="qs-sec"><b>{t("按规定留着")}</b></div>
        {(plan.retained || []).filter((x: any) => x.why).map((x: any, i: number) => <QsRow key={x.table} i={i} lead={<QsDot state="ok" />} title={td(x.why)} desc={x.table} />)}
      </>}
    </QsCard>
    <QsCard title={t("演练记录")}>
      {ls === "loading" ? <QsSkelRow i={0} />
        : ls === "old" ? <div className="qs-note">{t("需要升级服务端后才能使用这个功能")}</div>
        : ls === "err" ? <LoadFail msg={err} onRetry={() => { setLs("loading"); void load(); }} color="var(--qs-warn)" />
        : !runs.length ? <div className="qs-note">{t("还没有演练记录。")}</div>
        : groupByDay(runs, (r) => r.at).map((g) => (
          <section key={g.key}><QsDay label={g.label} n={g.rows.length} />
            {g.rows.map((r: any, i: number) => (
              <QsRow key={r.id} i={i} first={i === 0} lead={<QsDot state={r.status === "passed" ? "ok" : r.status === "failed" ? "bad" : "wait"} />}
                title={t(r.summary?.mode === "full" ? "完整演练" : "删除预演")}
                desc={`${hm(toDate(r.at))} · ${t(r.status === "passed" ? "通过" : r.status === "failed" ? "没通过" : "部分完成")}${r.summary?.rows != null ? ` · ${r.summary.rows} ${t("行")}` : ""}`} />
            ))}
          </section>
        ))}
    </QsCard>
  </>);
}
