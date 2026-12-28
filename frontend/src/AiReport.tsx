// AI 同事月度表现报告——2.0 外壳「管理 → AI 同事月报」，老板与经理看。每位同事一行：办成的事 / 没办成 / 被安全规则拦下 /
// 转给真人 / 交审批 / 被纠正 / 花了多少积分。数据全来自 GET /api/dashboard/ai-report（后端只统计次数·不存原文）；某一列
// 这套部署统计不到 → 显示「—」并说明，绝不当成 0。读不到分三态（404＝需要升级服务端 / 其它＝LoadFail / 读到才显示）。老
// 板可在这里关掉 / 打开月报（企业级开关 FF_AI_MONTHLY_REPORT）。
import { useCallback, useEffect, useState } from "react";
import { api } from "./api";
import { commerceApi } from "./commerceApi";
import { t, td, tf, useLang } from "./i18n";
import { LoadFail, loadErrMsg } from "./panelState";
import { QsCard, QsPill, QsStat, QsSwitch } from "./SysUI";
import { cellText, missOf, pointsTotalText } from "./aiReportView";   // 统计不到的列一律「—」，不当 0 加进去
import AiWorklogPanel from "./AiWorklogPanel";   // AI 工作日志 + 价值（老板 / 经理）

const FLAG = "FF_AI_MONTHLY_REPORT";

function months(n: number): string[] {
  const out: string[] = [];
  const d = new Date();
  for (let i = 0; i < n; i++) {
    const x = new Date(d.getFullYear(), d.getMonth() - i, 1);
    out.push(`${x.getFullYear()}-${String(x.getMonth() + 1).padStart(2, "0")}`);
  }
  return out;
}

const COLS: Array<[string, string]> = [["done", "办成的事"], ["failed", "没办成"], ["blocked", "被安全规则拦下"],
  ["handoff", "转给真人"], ["approvals", "交审批"], ["corrected", "被纠正"]];

export default function AiReport({ demo, narrow, isBoss }: { demo?: boolean; narrow?: boolean; isBoss?: boolean }) {
  useLang();
  const ms = months(6);
  const [month, setMonth] = useState(ms[0]);
  const [data, setData] = useState<any>(null);
  const [fail, setFail] = useState<string | null>(null);
  const [outdated, setOutdated] = useState(false);
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState("");

  const load = useCallback(async () => {
    if (demo) {
      setData({ month, agents: [{ agent: "sales", name: "Aria", done: 128, failed: 4, blocked: 1, handoff: 0, approvals: 6, corrected: 3, reviewer_fixed: 1, points: 18420, calls: 260 },
        { agent: "concierge", name: "Ann", done: 312, failed: 9, blocked: 2, handoff: 14, approvals: 0, corrected: 5, reviewer_fixed: 0, points: 9200, calls: 410 }],
        totals: { done: 440, failed: 13, blocked: 3, handoff: 14, approvals: 6, corrected: 8, reviewer_fixed: 1, points: 27620 },
        unavailable: [], per_agent_points: true, can_toggle: true }); return;
    }
    try { setData(await commerceApi.aiReport(month)); setFail(null); }
    catch (e: any) { if (e?.status === 404) setOutdated(true); else setFail(loadErrMsg(e)); }
  }, [demo, month]);
  useEffect(() => { setData(null); setFail(null); void load(); }, [load]);

  const un: string[] = data?.unavailable || [];
  const miss = (k: string) => missOf(un, k);
  const cell = (r: any, k: string) => cellText(r, k, un);
  const tot = data?.totals || {};
  const ptsTxt = pointsTotalText(tot, un);

  const toggle = async (on: boolean) => {
    if (demo || busy) return;
    setBusy(true); setNote("");
    try { await api.setFlag(FLAG, on); setNote(on ? t("已打开月度报告") : t("已关闭月度报告（不再统计，也不再月初推送）")); void load(); }
    catch (e: any) { setNote(e?.detail ? td(e.detail) : t("没改成，请稍后再试")); }
    finally { setBusy(false); }
  };

  return (
    <div className={`qs qs-page${narrow ? " qs-one" : ""}`}>
      <section className="qs-hero qs-in" aria-label={t("AI 同事月报")}>
        <div className="qs-hero-main">
          <div style={{ minWidth: 0 }}>
            <div className="qs-hero-tt">{t("AI 同事月报")}</div>
            <div className="qs-hero-sub">{t("每位 AI 同事这个月办成了多少、转给真人多少、被纠正多少、花了多少积分。只统计次数，不保存对话原文。")}</div>
          </div>
        </div>
        <div className="qs-hero-side">
          <select value={month} onChange={(e) => setMonth(e.target.value)} aria-label={t("月份")}
            style={{ fontSize: 13.5, padding: "6px 10px", borderRadius: 10, border: "1px solid var(--qs-line2)", background: "#fff", color: "var(--qs-ink)", fontFamily: "inherit" }}>
            {ms.map((m) => <option key={m} value={m}>{m}</option>)}
          </select>
        </div>
      </section>
      {outdated ? <QsCard><div className="qs-note">{t("需要升级服务端后才能使用 AI 同事月报")}</div></QsCard>
        : fail !== null ? <QsCard><LoadFail msg={fail} onRetry={() => { setData(null); setFail(null); void load(); }} color="var(--qs-warn)" /></QsCard>
        : !data ? <QsCard><div className="qs-note">{t("正在载入…")}</div></QsCard>
        : data.off ? (
          <QsCard title={t("月度报告已关闭")}>
            <div className="qs-note">{td(String(data.note || ""))}</div>
            {isBoss && <QsSwitch on={false} onChange={() => toggle(true)} disabled={busy} label={t("打开月度报告")} />}
          </QsCard>
        ) : (<>
          <QsCard title={tf("{x} 合计", { x: data.month })}>
            <div style={{ display: "grid", gridTemplateColumns: narrow ? "repeat(2, minmax(0, 1fr))" : "repeat(5, minmax(0, 1fr))", gap: 10, padding: "4px 0 6px" }}>
              <QsStat value={cell(tot, "done")} label={t("办成的事")} />
              <QsStat value={cell(tot, "handoff")} label={t("转给真人")} />
              <QsStat value={cell(tot, "approvals")} label={t("交审批")} />
              <QsStat value={cell(tot, "corrected")} label={t("被纠正")} />
              <QsStat value={ptsTxt} label={t("花了多少积分")} />
            </div>
            {un.length > 0 && <div className="qs-note">{t("标「—」的这套部署下统计不到（不是 0）。")}</div>}
            {data.note && <div className="qs-note">{td(String(data.note))}</div>}
          </QsCard>
          <QsCard title={t("按同事")} sub={data.per_agent_points === false ? t("积分按同事拆不开（服务方统一计费），这里显示的是每位同事的使用次数") : ""}>
            {!(data.agents || []).length ? <div className="qs-note" style={{ padding: "12px 0" }}>{t("这个月还没有记录")}</div> : (
              <div style={{ overflowX: "auto" }}>
                <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 13.5 }}>
                  <thead><tr style={{ color: "var(--qs-ink3)", textAlign: "right" }}>
                    <th style={{ textAlign: "left", padding: "6px 4px", fontWeight: 500 }}>{t("同事")}</th>
                    {COLS.map(([k, l]) => <th key={k} style={{ padding: "6px 4px", fontWeight: 500, whiteSpace: "nowrap" }}>{t(l)}</th>)}
                    <th style={{ padding: "6px 4px", fontWeight: 500 }}>{data.per_agent_points === false ? t("使用次数") : t("积分")}</th>
                  </tr></thead>
                  <tbody>{(data.agents || []).map((r: any) => (
                    <tr key={r.agent} style={{ borderTop: "1px solid var(--qs-line)", textAlign: "right" }}>
                      <td style={{ textAlign: "left", padding: "8px 4px" }}>{td(String(r.name || ""))}</td>
                      {COLS.map(([k]) => <td key={k} style={{ padding: "8px 4px" }}>{cell(r, k)}</td>)}
                      <td style={{ padding: "8px 4px" }}>{data.per_agent_points === false ? Number(r.calls || 0).toLocaleString()
                        : miss("points") ? "—" : Number(r.points || 0).toLocaleString()}</td>
                    </tr>))}</tbody>
                </table>
              </div>
            )}
          </QsCard>
          {data.automation && (
            <QsCard title={t("这个月自动办成（估算）")}>
              <div className="qs-note">{tf("AI 同事这个月自动办成 {x} 件，约省 {y} 次手工操作，信息不一致自动收敛 {z} 件。这是按次数折算的估算。", {
                x: Number(data.automation.done || 0).toLocaleString(), y: Number(data.automation.manual_steps_est || 0).toLocaleString(),
                z: Number(data.automation.conflicts_resolved || 0).toLocaleString() })}</div>
            </QsCard>
          )}
          {isBoss && data.can_toggle && (
            <QsCard title={t("月初推送")}>
              <div style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
                <QsSwitch on onChange={() => toggle(false)} disabled={busy} label={t("关闭月度报告")} />
                <span className="qs-note" style={{ padding: 0 }}>{t("每月 1 日把上个月的报告推给老板和经理；关掉后不再统计、也不再推送。")}</span>
                {note && <QsPill tone="acc">{note}</QsPill>}
              </div>
            </QsCard>
          )}
        </>)}
      <AiWorklogPanel demo={demo} narrow={narrow} />
    </div>
  );
}
