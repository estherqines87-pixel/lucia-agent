// 隔离与演练 ›「群发预演」（只老板·只读·不调用 AI·不扣积分）。群发前先看 3 个真实客户各自收到的样子：营销外呼一轮（团购
// / 活动 / 回访）或自己写的一段文字（占位 {客户名} 等）。每一份都过与对外发布同一套检查（受管制品带价 / 内部用语 / 绝对
// 化用语…），会被拦的标出来。这里不发送任何东西。
import { useState } from "react";
import { t, td, useLang } from "./i18n";
import { iso } from "./isolationApi";
import { loadErrMsg } from "./panelState";
import { QsBtn, QsCard, QsDot, QsPill, QsRow } from "./SysUI";

// 默认模板与占位名是数据（后端按这几个中文占位名代入），不进界面词典
const TPL0 = '{客户名}的{联系人}您好，';
const PH = '{客户名} {联系人} {省份} {等级} {身份}';
const sel = { height: 32, borderRadius: 8, border: "1px solid #d9d5e3", background: "#fff", padding: "0 8px", fontFamily: "inherit", fontSize: 13 } as const;

export default function BroadcastPreviewPanel({ demo, notify }: { demo?: boolean; notify: (m: string) => void }) {
  useLang();
  const [kind, setKind] = useState("回访");
  const [tpl, setTpl] = useState(TPL0);
  const [busy, setBusy] = useState(false);
  const [res, setRes] = useState<any>(null);
  const run = async () => {
    if (busy) return;
    if (demo) { notify(t("演示模式下不会真的执行")); return; }
    setBusy(true); setRes(null);
    try { setRes(await iso.previewBroadcast(kind, kind === "custom" ? tpl : "")); }
    catch (e: any) { notify(td(String(e?.detail || "")) || loadErrMsg(e) || t("操作没成功，请稍后再试")); }
    finally { setBusy(false); }
  };
  return (<>
    <QsCard title={t("群发预演")} sub={t("群发前先看 3 个真实客户各自收到的样子；这里不发送")}>
      <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center", padding: "4px 0" }}>
        <select style={sel} value={kind} onChange={(e) => setKind(e.target.value)} aria-label={t("群发什么")}>
          <option value="回访">{t("营销外呼：回访")}</option><option value="团购">{t("营销外呼：团购")}</option>
          <option value="活动">{t("营销外呼：活动")}</option><option value="custom">{t("自己写一段")}</option>
        </select>
        <QsBtn kind="pri" disabled={busy} onClick={run}>{busy ? t("预演中…") : t("开始预演")}</QsBtn>
      </div>
      {kind === "custom" && <>
        <textarea value={tpl} onChange={(e) => setTpl(e.target.value)} maxLength={2000}
          style={{ width: "100%", boxSizing: "border-box", minHeight: 70, borderRadius: 10, border: "1px solid #d9d5e3", padding: "8px 10px", fontFamily: "inherit", fontSize: 13.5 }} />
        <div className="qs-note">{t("可用的占位：")}{PH}</div>
      </>}
    </QsCard>
    {res && <QsCard title={t("预演结果")} sub={`${t("这一轮大约会覆盖")} ${res.total_recipients} ${t("位客户")}`}>
      <div className="qs-note">{td(res.note)}</div>
      {(res.samples || []).map((s: any, i: number) => (
        <QsRow key={i} i={i} first={i === 0} lead={<QsDot state={s.ok ? "ok" : "bad"} />}
          title={<>{s.customer}{s.loyalty && <span style={{ marginLeft: 8 }}><QsPill tone="off">{t(s.loyalty)}</QsPill></span>}</>}
          desc={<span style={{ whiteSpace: "pre-wrap" }}>{s.text}</span>}
          why={!s.ok ? `${t("会被拦")}：${(s.blocked || []).map((b: any) => t(b.label)).join("、")}`
            : (s.warnings || []).length ? (s.warnings || []).map((w: string) => t(w)).join("、") : undefined}
          right={<QsPill tone={s.ok ? "ok" : "bad"}>{t(s.ok ? "能发" : "会被拦")}</QsPill>} />
      ))}
    </QsCard>}
  </>);
}
