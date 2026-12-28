// C6-2 通知中心里的「可撤销的自动操作」：AI 自动办了、但属于中风险的事（更新 CRM 阶段 / 按模板给客户发确认……），30 天内
// 老板或这件事的负责人在这里一键撤销。只列还能撤的；一条都没有 → 整块不出现（不写「没有」——读不到也不出现，旧后端 404
// 同样）。撤销前用应用内确认框（不用原生 confirm）；撤成 / 撤不成都如实说（后端给的人话）。
import { useEffect, useState } from "react";
import { api } from "./api";
import { uiConfirm } from "./confirm";
import { t, td, tf, useLang } from "./i18n";

export default function UndoableActions({ demo }: { demo?: boolean }) {
  useLang();
  const [rows, setRows] = useState<any[]>([]);
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(0);
  const load = () => {
    if (demo) return;
    api.aiWorklog({ undoable: true, days: 30 }).then((r: any) => { setRows(r?.items || []); setErr(""); })
      .catch((e: any) => { if (e?.status !== 404) setErr(t("可撤销的自动操作暂时读不到")); setRows([]); });
  };
  useEffect(load, [demo]);
  if (demo || (!rows.length && !err)) return null;
  const undo = async (r: any) => {
    if (busy) return;
    if (!(await uiConfirm(tf("撤销这件自动操作？「{x}」", { x: td(r.summary) })))) return;
    setBusy(r.id);
    try { await api.aiWorklogUndo(r.id); setErr(""); load(); }
    catch (e: any) { setErr(td(e?.detail || "") || t("没撤成，请稍后再试")); load(); }
    finally { setBusy(0); }
  };
  return (
    <section data-qk-undoable style={{ padding: "10px 16px", borderBottom: "1px solid #ebe9f1", background: "#faf9fc" }}>
      <div style={{ fontSize: 12.5, fontWeight: 600, color: "#18171d", paddingBottom: 6 }}>{t("可撤销的自动操作")}</div>
      {err && <div role="alert" style={{ fontSize: 12, color: "#b45309", paddingBottom: 6 }}>{err}</div>}
      {rows.slice(0, 5).map((r: any) => (
        <div key={r.id} style={{ display: "flex", gap: 8, alignItems: "center", padding: "5px 0" }}>
          <div style={{ flex: 1, minWidth: 0 }}>
            <div style={{ fontSize: 13, color: "#18171d", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{td(r.summary)}</div>
            <div style={{ fontSize: 11.5, color: "#8d8a99" }}>{td(r.actor)} · {td(r.action_name)}{r.undo_until ? ` · ${tf("{x} 前可撤销", { x: String(r.undo_until).slice(5, 10) })}` : ""}</div>
          </div>
          <span role="button" className="qk-obtn" aria-disabled={!!busy} onClick={() => void undo(r)}
            tabIndex={0} onKeyDown={(e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); void undo(r); } }}
            style={{ height: 26, padding: "0 10px", borderRadius: 8, fontSize: 12, display: "inline-flex", alignItems: "center", background: "#fff",
              border: "1px solid #d9d5e3", color: "#2a2733", cursor: busy ? "default" : "pointer", opacity: busy ? 0.55 : 1, whiteSpace: "nowrap" }}>{t("撤销")}</span>
        </div>
      ))}
    </section>
  );
}
