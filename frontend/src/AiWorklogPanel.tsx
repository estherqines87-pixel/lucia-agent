// C6-9 AI 工作日志 + 每周价值——放在「AI 同事月报」页下面（老板 / 经理看全公司，可按人、按类别筛）。一行一件 AI 自动办的
// 事：谁办的 / 替谁办 / 做了什么 / 为什么 / 依据 / 结果 / 能否撤销（中风险的 30 天内可在通知中心一键撤销）。价值一栏只
// 有计数与估算，写明「估算」。读不到分三态：404＝需要升级服务端 / 其它＝LoadFail / 读到才显示（读不到绝不说「没有记录」）。
import { useCallback, useEffect, useState } from "react";
import { api } from "./api";
import { colon, t, td, tf, useLang } from "./i18n";
import { LoadFail, loadErrMsg } from "./panelState";
import { QsCard, QsStat } from "./SysUI";

const CATS: Array<[string, string]> = [["", "全部类别"], ["external_msg", "对外消息"], ["external_write", "写外部系统"],
  ["ticket", "建单"], ["notify", "通知"]];
const UNDO_CN: Record<string, string> = { open: "可撤销", undone: "已撤销", failed: "撤销没成功", expired: "已过撤销期", undoing: "撤销中" };

export default function AiWorklogPanel({ demo, narrow }: { demo?: boolean; narrow?: boolean }) {
  useLang();
  const [days, setDays] = useState(7);
  const [cat, setCat] = useState("");
  const [rows, setRows] = useState<any[] | null>(null);
  const [val, setVal] = useState<any>(null);
  const [fail, setFail] = useState<string | null>(null);
  const [outdated, setOutdated] = useState(false);
  const [off, setOff] = useState(false);

  const load = useCallback(async () => {
    if (demo) {
      setRows([{ id: 1, at: "", actor: "Iris", action_name: "追凭证（验收单 / 回单 / 流水）", summary: "请示例上传签字的验收单", why: "ERP 标了完成，客户还没确认验收",
        basis: "企业规矩：项目状态以验收单为准", ok: true, undo: "none", for: "Leo Parker" }]);
      setVal({ done: 36, manual_steps_est: 52, minutes_est: 140, conflicts_resolved: 4, approvals_asked: 3, note: "" });
      return;
    }
    try {
      const [r, v] = await Promise.all([api.aiWorklog({ days, category: cat || undefined }), api.aiWorklogValue(days)]);
      setOff(r?.enabled === false); setRows(r?.items || []); setVal(v); setFail(null);
    } catch (e: any) { if (e?.status === 404) setOutdated(true); else setFail(loadErrMsg(e)); }
  }, [demo, days, cat]);
  useEffect(() => { setRows(null); void load(); }, [load]);

  const selStyle = { fontSize: 13, padding: "5px 9px", borderRadius: 10, border: "1px solid var(--qs-line2)", background: "#fff", color: "var(--qs-ink)", fontFamily: "inherit" } as const;
  return (
    <QsCard title={t("AI 工作日志")} sub={t("AI 同事自动办的每一件事：谁办的、为什么、依据什么、结果如何、能不能撤销。")}
      action={<span style={{ display: "flex", gap: 8 }}>
        <select value={days} onChange={(e) => setDays(Number(e.target.value))} aria-label={t("时间范围")} style={selStyle}>
          {[7, 30, 90].map((d) => <option key={d} value={d}>{tf("近 {n} 天", { n: d })}</option>)}
        </select>
        <select value={cat} onChange={(e) => setCat(e.target.value)} aria-label={t("类别")} style={selStyle}>
          {CATS.map(([k, l]) => <option key={k} value={k}>{t(l)}</option>)}
        </select>
      </span>}>
      {outdated ? <div className="qs-note">{t("需要升级服务端后才能查看 AI 工作日志")}</div>
        : fail !== null ? <LoadFail msg={fail} onRetry={() => { setFail(null); void load(); }} color="var(--qs-warn)" />
        : rows === null ? <div className="qs-note">{t("正在载入…")}</div>
        : off ? <div className="qs-note">{t("AI 工作日志这台没开（服务方运维开关关着）。")}</div>
        : (<>
          {val && (
            <div style={{ display: "grid", gridTemplateColumns: narrow ? "repeat(2, minmax(0, 1fr))" : "repeat(4, minmax(0, 1fr))", gap: 10, padding: "4px 0 8px" }}>
              <QsStat value={Number(val.done || 0).toLocaleString()} label={t("自动办成")} />
              <QsStat value={Number(val.manual_steps_est || 0).toLocaleString()} label={t("约省手工操作（估算）")} />
              <QsStat value={Number(val.conflicts_resolved || 0).toLocaleString()} label={t("信息不一致自动收敛")} />
              <QsStat value={typeof val.approvals_asked === "number" ? val.approvals_asked.toLocaleString() : "—"} label={t("找人拍板")} />
            </div>
          )}
          {val && <div className="qs-note">{t("「约省手工操作」是按每件事平常要人手做几次折算的估算，不是精确统计；没有用到任何金额或聊天原文。")}</div>}
          {!rows.length ? <div className="qs-note" style={{ padding: "10px 0" }}>{t("这段时间 AI 同事还没有自动办过事。")}</div>
            : rows.map((r: any, i: number) => (
              <div key={r.id} data-worklog={r.id} style={{ padding: "9px 0", borderTop: i ? "1px solid var(--qs-line)" : "none" }}>
                <div style={{ display: "flex", gap: 8, alignItems: "baseline", flexWrap: "wrap" }}>
                  <span style={{ fontSize: 13.5, fontWeight: 600 }}>{td(r.action_name)}</span>
                  <span style={{ fontSize: 12, color: "var(--qs-ink3)" }}>{td(r.actor)}{r.for ? ` · ${tf("替 {x}", { x: td(r.for) })}` : ""}{r.at ? ` · ${String(r.at).slice(5, 16).replace("T", " ")}` : ""}</span>
                  <span style={{ fontSize: 11.5, marginLeft: "auto", color: r.ok ? "var(--qs-ok, #15803d)" : "var(--qs-warn)" }}>{r.ok ? t("办成了") : t("没办成")}</span>
                  {UNDO_CN[r.undo] && <span style={{ fontSize: 11.5, color: "var(--qs-ink3)" }}>{t(UNDO_CN[r.undo])}</span>}
                </div>
                <div style={{ fontSize: 13, marginTop: 2, wordBreak: "break-word" }}>{td(r.summary)}</div>
                {(r.why || r.basis) && <div style={{ fontSize: 12, color: "var(--qs-ink3)", marginTop: 2 }}>
                  {r.why ? `${t("为什么")}${colon()}${td(r.why)}` : ""}{r.why && r.basis ? " · " : ""}{r.basis ? `${t("依据")}${colon()}${td(r.basis)}` : ""}</div>}
                {r.result && !r.ok && <div style={{ fontSize: 12, color: "var(--qs-warn)", marginTop: 2 }}>{td(r.result)}</div>}
              </div>
            ))}
        </>)}
    </QsCard>
  );
}
