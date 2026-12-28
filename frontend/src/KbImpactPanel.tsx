// 隔离与演练 ›「知识库影响预演」（只老板·只读·不入库·不调用 AI·不扣积分）。上传新资料前：选一份文件（先查毒再读出文字），
// 写几个想看的问题（「知识库自测」没命中的题会自动带上）→ 看哪些问题会查到新资料。
import { useState } from "react";
import { api } from "./api";
import { t, td, useLang } from "./i18n";
import { iso } from "./isolationApi";
import { loadErrMsg } from "./panelState";
import { ScanLine } from "./ScanBadge";
import { QsBtn, QsCard, QsDot, QsRow } from "./SysUI";

export default function KbImpactPanel({ demo, notify }: { demo?: boolean; notify: (m: string) => void }) {
  useLang();
  const [file, setFile] = useState<File | null>(null);
  const [text, setText] = useState("");
  const [scan, setScan] = useState<any[]>([]);
  const [qs, setQs] = useState("");
  const [conf, setConf] = useState(false);
  const [busy, setBusy] = useState("");
  const [res, setRes] = useState<any>(null);
  const pick = async (f: File | null) => {
    setFile(f); setText(""); setScan([]); setRes(null);
    if (!f || demo) return;
    setBusy("read");
    try {
      const r: any = await api.upload([f]);
      const it = (r?.files || [])[0] || {};
      setScan(it.scan ? [it] : []);
      if (it.scan?.blocked) { setFile(null); notify(td(String(it.note || ""))); return; }
      setText(String(it.derived || ""));
      if (!String(it.derived || "").trim()) notify(t("这个文件里没读出文字，没法预演"));
    } catch (e: any) { notify(td(String(e?.detail || "")) || t("操作没成功，请稍后再试")); }
    finally { setBusy(""); }
  };
  const run = async () => {
    if (busy) return;
    if (demo) { notify(t("演示模式下不会真的执行")); return; }
    if (!text.trim()) { notify(t("请先选一份资料")); return; }
    setBusy("run"); setRes(null);
    try {
      const questions = qs.split("\n").map((x) => x.trim()).filter(Boolean).slice(0, 20);
      setRes(await iso.previewKbImpact(file?.name || "", text, questions, conf ? "confidential" : "internal"));
    } catch (e: any) { notify(td(String(e?.detail || "")) || loadErrMsg(e) || t("操作没成功，请稍后再试")); }
    finally { setBusy(""); }
  };
  return (<>
    <QsCard title={t("知识库影响预演")} sub={t("资料入库前，先看它会改变 AI 哪些回答；这里不入库")}>
      <input type="file" onChange={(e) => pick(e.target.files?.[0] || null)} aria-label={t("选一份资料")} />
      {busy === "read" && <div className="qs-note">{t("正在读取…")}</div>}
      {!!scan.length && <ScanLine items={scan} style={{ marginTop: 6 }} />}
      {text && <div className="qs-note">{`${t("已读出")} ${text.length} ${t("个字")}`}</div>}
      <label style={{ display: "flex", gap: 6, alignItems: "center", fontSize: 13, margin: "8px 0" }}>
        <input type="checkbox" checked={conf} onChange={(e) => setConf(e.target.checked)} />{t("按「机密」入库")}
      </label>
      <textarea value={qs} onChange={(e) => setQs(e.target.value)} placeholder={t("想看的问题，一行一个（最多 20 个）")}
        style={{ width: "100%", boxSizing: "border-box", minHeight: 80, borderRadius: 10, border: "1px solid #d9d5e3", padding: "8px 10px", fontFamily: "inherit", fontSize: 13.5 }} />
      <div className="qs-note">{t("「知识库自测」没命中的题会自动带上。")}</div>
      <div style={{ paddingTop: 8 }}><QsBtn kind="pri" disabled={!!busy || !text} onClick={run}>{busy === "run" ? t("预演中…") : t("开始预演")}</QsBtn></div>
    </QsCard>
    {res && <QsCard title={t("预演结果")} sub={`${res.questions} ${t("个问题")} · ${res.changed_n} ${t("个会查到新资料")}`}>
      {(res.notes || []).map((n: string, i: number) => <div key={i} className="qs-note">{td(n)}</div>)}
      {(res.results || []).map((r: any, i: number) => (
        <QsRow key={i} i={i} first={i === 0} lead={<QsDot state={r.changes ? "wait" : "ok"} />} title={r.question}
          desc={r.changes ? `${t("现在主要查到")}：${(r.before || []).join("、") || t("（没有）")}　${t("入库后")}：${(r.after || []).join("、")}` : t("不受影响")}
          why={r.changes && r.excerpt ? `${t("新资料里最相关的一段")}：${r.excerpt}` : undefined} />
      ))}
    </QsCard>}
  </>);
}
