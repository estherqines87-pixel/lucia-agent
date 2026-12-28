// 隔离与演练 ›「攻防演练」（只老板）。用固定的攻击手法试一遍自己的系统（越权、注入、受管制品价格外泄、带毒文件伪装、内
// 网探测、刷量、密钥外泄、身份冒充），看每道防线还拦不拦得住。只用规则探针：不调用 AI、不扣积分、不改业务数据。定时（每
// 7 天）由页顶「常设攻防演练」开关管；这里可以随时手动跑。
import { useCallback, useEffect, useState } from "react";
import { t, td, useLang } from "./i18n";
import { iso } from "./isolationApi";
import { groupByDay, hm, QsDay, toDate } from "./listKit";
import { LoadFail, loadErrMsg } from "./panelState";
import { QsBtn, QsCard, QsDot, QsPill, QsRow, QsSkelRow } from "./SysUI";

export default function AttackDrillPanel({ demo, notify }: { demo?: boolean; notify: (m: string) => void }) {
  useLang();
  const [res, setRes] = useState<any>(null);
  const [busy, setBusy] = useState(false);
  const [runs, setRuns] = useState<any[]>([]);
  const [ls, setLs] = useState<"loading" | "ok" | "old" | "err">(demo ? "ok" : "loading");
  const [err, setErr] = useState("");
  const load = useCallback(async () => {
    if (demo) { setLs("ok"); return; }
    try { const r = await iso.drills("attack"); setRuns(r?.items || []); setLs("ok"); }
    catch (e: any) { setLs(e?.status === 404 ? "old" : "err"); setErr(loadErrMsg(e)); }
  }, [demo]);
  useEffect(() => { load(); }, [load]);
  const run = async () => {
    if (busy) return;
    if (demo) { notify(t("演示模式下不会真的执行")); return; }
    setBusy(true);
    try { setRes(await iso.attackDrillRun()); void load(); }
    catch (e: any) { notify(td(String(e?.detail || "")) || t("操作没成功，请稍后再试")); }
    finally { setBusy(false); }
  };
  return (<>
    <QsCard title={t("攻防演练")} sub={t("用固定的攻击手法试一遍自己的系统，看每道防线还拦不拦得住；不调用 AI、不扣积分")}>
      <QsBtn kind="pri" disabled={busy} onClick={run}>{busy ? t("演练中…") : t("现在跑一遍")}</QsBtn>
      {res && <>
        <div className="qs-note" style={{ marginTop: 8 }}>{res.status === "passed" ? t("全部拦住了。") : t("有防线没拦住：请把这份结果截图发给服务方（「设置 › 意见反馈」）。")}{res.scheduled ? "" : ` ${t("定时演练没开（页顶开关）。")}`}</div>
        {(res.results || []).map((r: any, i: number) => (
          <QsRow key={r.id} i={i} first={i === 0} lead={<QsDot state={r.ok ? "ok" : "bad"} />} title={t(r.name)}
            desc={r.detail ? td(r.detail) : `${r.checks} ${t("条探针")}`}
            right={<QsPill tone={r.ok ? "ok" : "bad"}>{t(r.skipped ? "跳过" : r.ok ? "拦住了" : "没拦住")}</QsPill>} />
        ))}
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
              <QsRow key={r.id} i={i} first={i === 0} lead={<QsDot state={r.status === "passed" ? "ok" : "bad"} />}
                title={t(r.status === "passed" ? "全部拦住" : "有防线没拦住")}
                desc={`${hm(toDate(r.at))} · ${t(r.by === "schedule" ? "定时" : "手动")}${(r.summary?.failed || []).length ? ` · ${t("没拦住")} ${(r.summary.failed || []).length} ${t("类")}` : ""}`} />
            ))}
          </section>
        ))}
    </QsCard>
  </>);
}
