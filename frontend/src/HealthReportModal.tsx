// 系统健康报告（确定性·不调 AI·重做）。数据=调用方传入的 ReportRow[]（systemReport.allRows：上线检查 ∪ 三道闸按 id 去重
// + 服务 + 渠道），头部「N 项需要处理」与「重新检查」完成提示、系统上线页顶部计数都是 summarize() 同一个函数 → 数字=列
// 表。重新检查：每行先转圈+骨架闪光（检查中）→ 结果图标依次弹出；弹窗顶边一条细的流动光带=「正在检查」，查完消失。
import { useEffect, useRef, useState } from "react";
import { t, td, useLang, tn } from "./i18n";
import { QsBtn, QsIcon, QsLink, QsModal, QsRow, QsSkelRow, QsStatus, QsX } from "./SysUI";
import { summarize, type ReportRow, type ReportGroup } from "./systemReport";

export type HealthAct = { label: string; run: () => void } | null;

const GROUPS: Array<[ReportGroup, string]> = [["launch", "上线检查"], ["service", "服务"], ["channel", "渠道"], ["publish", "发布渠道"],
  ["connection", "CRM 与进销存连接"]];   // 页顶计数并入这两类连接，报告里也列出来（数字 = 列表）
const STATE_TXT: Record<string, string> = { ok: "正常", bad: "需要处理", off: "未开通", na: "", wait: "检测中" };
const hhmm = (ms: number): string => {
  try { const d = new Date(ms); return `${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}:${String(d.getSeconds()).padStart(2, "0")}`; }
  catch { return ""; }
};

export default function HealthReportModal({ rows, checkedAt, onRecheck, onClose, demo, act }: {
  rows: ReportRow[];
  checkedAt: number;
  onRecheck: () => Promise<any>;
  onClose: () => void;
  demo?: boolean;
  act?: (r: ReportRow) => HealthAct;
}) {
  useLang();
  const [busy, setBusy] = useState(false);
  const [pop, setPop] = useState(0);            // 每次查完 +1 → 状态图标弹出一次
  const alive = useRef(true);
  useEffect(() => () => { alive.current = false; }, []);
  const sum = summarize(rows);
  const again = async () => {
    if (busy) return;
    setBusy(true);
    const t0 = Date.now();
    try { await onRecheck(); } finally {
      // 至少停留 600ms：太快的话「检查中」一闪而过，看不出确实重查了
      const wait = Math.max(0, 600 - (Date.now() - t0));
      window.setTimeout(() => { if (alive.current) { setBusy(false); setPop((p) => p + 1); } }, wait);
    }
  };
  const good = !sum.bad && !sum.wait;
  return (
    <QsModal onClose={onClose} width={640} label={t("系统健康报告")} top={busy ? <div className="qs-ailine" /> : <div style={{ height: 2 }} />}>
      <div className="qs-modal-hd" style={{ alignItems: "center", borderBottom: "1px solid var(--qs-line)" }}>
        <span key={`h${pop}`} className={pop ? "qs-ico pop" : undefined} style={{ width: 44, height: 44, borderRadius: 12, flex: "0 0 auto", display: "inline-flex", alignItems: "center", justifyContent: "center",
          background: busy ? "#f3f2f6" : good ? "var(--qs-ok-soft)" : "var(--qs-warn-soft)", color: busy ? "var(--qs-ink3)" : good ? "var(--qs-ok)" : "var(--qs-warn)" }}>
          {busy ? <span className="qs-ico wait" style={{ margin: 0 }} /> : <QsIcon name={good ? "check" : "report"} size={22} />}
        </span>
        <div style={{ flex: 1, minWidth: 0 }}>
          <div style={{ fontSize: 17, fontWeight: 600, lineHeight: "24px", display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
            {busy ? t("正在检查…") : sum.bad ? `${sum.bad} ${t("项需要处理")}` : sum.wait ? t("部分项目检测中") : t("全部正常")}
            {demo && <span style={{ fontSize: 12, fontWeight: 500, color: "var(--qs-ink3)", border: "1px solid var(--qs-line)", borderRadius: 99, padding: "0 7px" }}>{t("演示")}</span>}
          </div>
          <div style={{ fontSize: 13, color: "var(--qs-ink3)", marginTop: 2 }}>
            {t("系统健康报告")} · {t("检查于")} {hhmm(checkedAt)} · {t("共")} {tn(sum.total, "项")}
            {sum.off ? ` · ${sum.off} ${t("项未开通")}` : ""}
          </div>
        </div>
        <QsX onClick={onClose} />
      </div>
      <div className="qs-modal-bd" style={{ paddingTop: 4 }}>
        {GROUPS.map(([g, title]) => {
          const list = rows.filter((r) => r.group === g);
          if (!list.length) return null;
          const gs = summarize(list);
          // 组内顺序：需要处理在前，其余保持原序
          const sorted = [...list.filter((r) => r.state === "bad"), ...list.filter((r) => r.state !== "bad")];
          return (
            <div key={g} style={{ marginTop: 10 }}>
              <div className="qs-sec" style={{ paddingTop: 10 }}>
                <b style={{ color: "var(--qs-ink)", fontWeight: 600, fontSize: 13.5 }}>{t(title)}</b>
                <span className="qs-sec-r">{busy ? t("检查中") : gs.bad ? <span style={{ color: "var(--qs-warn)" }}>{gs.bad} {t("项需要处理")}</span> : `${gs.ok} ${t("项正常")}`}</span>
              </div>
              {busy ? sorted.map((r, i) => <QsSkelRow key={r.id} i={i} />) : sorted.map((r, i) => {
                const a = r.state === "ok" ? null : act?.(r) || null;
                return (
                  <QsRow key={`${r.id}-${pop}`} i={i} first={i === 0} lead={<QsStatus state={r.state} pop={pop > 0} />}
                    title={t(r.name)} tag={r.required ? <span className="qs-tag">{t("上线必需")}</span> : null}
                    desc={r.state === "bad" ? null : (r.detail ? td(r.detail) : null)}
                    why={r.state === "bad" ? (r.reason ? td(r.reason) : td(r.detail)) : null}
                    right={a ? <QsLink arrow onClick={() => { onClose(); a.run(); }}>{t(a.label)}</QsLink>
                      : r.state === "na" ? null : <span style={{ fontSize: 13, color: r.state === "ok" ? "var(--qs-ok)" : r.state === "bad" ? "var(--qs-warn)" : "var(--qs-ink3)" }}>{t(r.soon ? "即将开放" : STATE_TXT[r.state])}</span>} />
                );
              })}
            </div>
          );
        })}
        <div style={{ height: 8 }} />
      </div>
      <div className="qs-modal-ft">
        <span style={{ fontSize: 13, color: "var(--qs-ink3)", flex: "1 1 200px" }}>{t("数据来自系统实时探测，不经 AI 生成")}</span>
        <span style={{ display: "flex", gap: 10, marginLeft: "auto" }}>
          <QsBtn icon="refresh" onClick={again} disabled={busy}>{busy ? t("检查中…") : t("重新检查")}</QsBtn>
          <QsBtn kind="pri" onClick={onClose}>{t("完成")}</QsBtn>
        </span>
      </div>
    </QsModal>
  );
}
