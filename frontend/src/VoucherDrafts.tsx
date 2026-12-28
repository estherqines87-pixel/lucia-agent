// 「凭证草稿」页（只 2.0 外壳·能力「凭证起草」出厂老板 + 经理）：按来源起草 → 预览 / 改 → 导出成会计软件能导入的文件。
// 只起草不记账：这里没有任何写进会计软件的按钮；导出只是下载一个文件，由会计在自己的软件里导入、核对、入账。借贷与金额
// 全由后端规则算；AI 只在「待定科目」上、在固定费用科目里选（点了才用·按积分）。各家格式都标「待真实样本验证」。读接口
// 失败分三态（404 = 需要升级服务端 / 403 = 没有这项能力 / 其它 = LoadFail）；不用原生 prompt / confirm / alert。
import { useCallback, useEffect, useState } from "react";
import { uiConfirm } from "./confirm";
import { t, td, tf, useLang } from "./i18n";
import { insightsApi, saveExport } from "./insightsApi";
import { LoadFail, loadErrMsg } from "./panelState";
import SegSlide from "./SegSlide";
import { QsBtn, QsCard, QsFold, QsModal, QsPill, QsRow, QsSkelRow, QsX } from "./SysUI";

type Filter = "draft" | "exported" | "all";
const DIR: Record<string, string> = { sales: "销项", purchase: "进项", receipt: "收款", revenue: "确认收入", unknown: "方向待确认" };
const DEMO: any = {
  vouchers: [{ id: 1, status: "draft", date: "2026-11-05", direction: "sales", summary: "销售发票 No.1 华东客户", balanced: true, hidden: false,
    source_label: "发票识别 #12", notes: [], lines: [
      { side: "debit", key: "ar", code: "1122", name: "应收账款", aux: "华东客户", amount: "1130.00" },
      { side: "credit", key: "revenue", code: "6001", name: "主营业务收入", aux: "", amount: "1000.00" },
      { side: "credit", key: "vat_out", code: "2221", name: "应交税费—应交增值税（销项税额）", aux: "", amount: "130.00" }] }],
  config: { standard: "cn_cas", codes: {}, datev: { consultant: "", client: "", fy_start: "0101", account_len: 4 } },
  formats: [{ key: "yonyou", name: "用友（凭证引入 Excel）", note: "待真实样本验证：列名照官方导入说明整理，第一次用请先在会计软件里试导一张。" }],
  standards: [{ key: "cn_cas", name: "企业会计准则" }], accounts: [], sources: [{ key: "invoices", name: "确认过的发票" }, { key: "receipts", name: "对账配上的收款" }],
};
const today = () => new Date().toISOString().slice(0, 10);
const monthAgo = () => new Date(Date.now() - 31 * 86400000).toISOString().slice(0, 10);

export default function VoucherDrafts({ demo, notify }: { demo?: boolean; notify: (m: string) => void; narrow?: boolean }) {
  useLang();
  const [data, setData] = useState<any>(demo ? DEMO : null);
  const [err, setErr] = useState<any>(null);
  const [filter, setFilter] = useState<Filter>("draft");
  const [srcs, setSrcs] = useState<string[]>(["invoices", "receipts"]);
  const [since, setSince] = useState(monthAgo());
  const [until, setUntil] = useState(today());
  const [fmt, setFmt] = useState("yonyou");
  const [busy, setBusy] = useState(false);
  const [open, setOpen] = useState<any>(null);
  const load = useCallback(() => {
    if (demo) return;
    setErr(null);
    insightsApi.vouchers(filter === "all" ? "" : filter).then(setData).catch((e: any) => setErr(e || {}));
  }, [demo, filter]);
  useEffect(load, [load]);
  const fail = (e: any) => notify(loadErrMsg(e) ? td(loadErrMsg(e)) : t("没有成功，请稍后再试"));
  const draft = async () => {
    if (demo) { notify(t("演示模式不会真的起草")); return; }
    setBusy(true);
    try {
      const r = await insightsApi.voucherDraft(srcs, since, until);
      notify(tf("新起草 {n} 张（已起草过的跳过 {a} 张，涉及受管制品不出金额 {b} 张）", { n: r.created, a: r.skipped_existing, b: r.hidden }));
      load();
    } catch (e: any) { fail(e); } finally { setBusy(false); }
  };
  const doExport = async () => {
    const ids = (data?.vouchers || []).filter((v: any) => v.status !== "discarded").map((v: any) => v.id);
    if (!ids.length) { notify(t("这一栏没有可导出的凭证")); return; }
    if (demo) { notify(t("演示模式不会真的导出")); return; }
    setBusy(true);
    try {
      const r = await insightsApi.voucherExport(ids, fmt);
      const ok = saveExport(r);
      notify(ok ? tf("已导出 {n} 张，{a} 张没导出（原因见每张凭证）", { n: r.ids.length, a: r.skipped.length }) : t("没有可以导出的凭证（原因见每张凭证）"));
      load();
    } catch (e: any) { fail(e); } finally { setBusy(false); }
  };
  const suggestAll = async () => {
    const ids = (data?.vouchers || []).filter((v: any) => v.status === "draft" && (v.lines || []).some((l: any) => l.key === "suspense")).map((v: any) => v.id);
    if (!ids.length) { notify(t("没有待定科目的凭证")); return; }
    if (!(await uiConfirm(tf("请 AI 给 {n} 张凭证的待定费用科目各选一个（只看品名和卖方，不看金额，按积分扣）？", { n: ids.length })))) return;
    if (demo) { notify(t("演示模式不会真的调用")); return; }
    setBusy(true);
    try { const r = await insightsApi.voucherSuggest(ids); notify(tf("AI 建议了 {n} 张，请逐张核对", { n: r.suggested })); load(); }
    catch (e: any) { fail(e); } finally { setBusy(false); }
  };

  if (err) return <QsCard title={t("凭证草稿")}>{err.status === 404
    ? <div style={{ color: "#c2410c", fontSize: 13.5 }}>{t("需要先升级服务端，才能使用凭证草稿")}</div>
    : (err.status === 403 || err.status === 409) ? <div style={{ color: "#c2410c", fontSize: 13.5 }}>{td(loadErrMsg(err)) || t("你暂时用不了凭证起草")}</div>
      : <LoadFail msg={loadErrMsg(err)} onRetry={load} />}</QsCard>;
  if (!data) return <QsCard title={t("凭证草稿")}><QsSkelRow i={0} /><QsSkelRow i={1} /></QsCard>;
  const vs: any[] = data.vouchers || [];
  const fmtNote = (data.formats || []).find((f: any) => f.key === fmt)?.note || "";
  return (<div style={{ display: "flex", flexDirection: "column", gap: 18 }}>
    <QsCard title={t("起草凭证")} sub={t("只出凭证草稿、不入账，永远不写进任何会计软件；导出文件给会计在自己的软件里导入")}>
      <div style={{ display: "flex", gap: 6, flexWrap: "wrap", marginBottom: 10 }}>
        {(data.sources || []).map((s: any) => {
          const on = srcs.includes(s.key);
          return <QsBtn key={s.key} sm kind={on ? "pri" : undefined} onClick={() => setSrcs(on ? srcs.filter((x) => x !== s.key) : [...srcs, s.key])}>{td(s.name)}</QsBtn>;
        })}
      </div>
      <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap", fontSize: 13, marginBottom: 10 }}>
        <span>{t("从")}</span><input type="date" value={since} onChange={(e) => setSince(e.target.value)} style={dateBox} />
        <span>{t("到")}</span><input type="date" value={until} onChange={(e) => setUntil(e.target.value)} style={dateBox} />
      </div>
      <QsBtn kind="pri" disabled={busy || !srcs.length} onClick={() => void draft()}>{busy ? t("正在处理…") : t("按规则起草")}</QsBtn>
      <div style={{ fontSize: 12.5, color: "#8d8a99", marginTop: 8 }}>{t("借贷和金额全按规则从单据、流水算出；同一张单据只起草一次；品名对不上产品的进项发票，费用科目先标「待定」。")}</div>
    </QsCard>

    <QsCard title={t("凭证草稿")} action={<SegSlide size="sm" value={filter} onChange={setFilter}
      options={[["draft", t("草稿")], ["exported", t("已导出")], ["all", t("全部")]]} />}>
      {vs.length === 0 ? <div style={{ fontSize: 13.5, color: "#8d8a99" }}>{t("这一栏现在没有凭证")}</div>
        : vs.map((v, i) => <QsRow key={v.id} i={i} first={i === 0} onClick={() => setOpen(v)} go
          title={`${v.date || "—"} · ${td(v.summary || "")}`}
          tag={<span style={{ marginLeft: 8, display: "inline-flex", gap: 6 }}>
            <QsPill tone="off">{t(DIR[v.direction] || "其它")}</QsPill>
            {v.hidden ? <QsPill tone="bad">{t("金额不显示")}</QsPill> : !v.balanced ? <QsPill tone="bad">{t("借贷不平")}</QsPill> : null}
            {(v.lines || []).some((l: any) => l.key === "suspense") && <QsPill tone="acc">{t("有待定科目")}</QsPill>}
            {v.ai && <QsPill tone="acc">{t("AI 建议")}</QsPill>}
            {v.status === "exported" && <QsPill tone="ok">{t("已导出")}</QsPill>}</span>}
          desc={(v.lines || []).map((l: any) => `${l.side === "debit" ? t("借") : t("贷")} ${td(l.name)} ${l.amount ?? t("金额不显示")}`).join(" · ")}
          why={(v.notes || []).length ? td(v.notes[0]) : undefined} />)}
    </QsCard>

    <QsCard title={t("导出给会计软件")} sub={t("只生成文件下载，不连任何会计软件")}>
      <div style={{ display: "flex", gap: 6, flexWrap: "wrap", marginBottom: 8 }}>
        {(data.formats || []).map((f: any) => <QsBtn key={f.key} sm kind={f.key === fmt ? "pri" : undefined} onClick={() => setFmt(f.key)}>{td(f.name)}</QsBtn>)}
      </div>
      {fmtNote && <div style={{ fontSize: 12.5, color: "#b45309", marginBottom: 8 }}>{td(fmtNote)}</div>}
      <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
        <QsBtn kind="pri" disabled={busy} onClick={() => void doExport()}>{t("导出这一栏")}</QsBtn>
        <QsBtn disabled={busy} onClick={() => void suggestAll()}>{t("AI 建议待定科目")}</QsBtn>
      </div>
    </QsCard>

    <AccountMap demo={demo} data={data} notify={notify} onSaved={load} />
    {open && <VoucherSheet demo={demo} v={open} accounts={data.accounts || []} notify={notify}
      onClose={(changed) => { setOpen(null); if (changed) load(); }} />}
  </div>);
}

const dateBox = { height: 30, borderRadius: 8, border: "1px solid #d9d5e3", padding: "0 8px", fontFamily: "inherit" } as const;

function AccountMap({ demo, data, notify, onSaved }: { demo?: boolean; data: any; notify: (m: string) => void; onSaved: () => void }) {
  const cfg = data.config || {};
  const [std, setStd] = useState<string>(cfg.standard || "cn_cas");
  const [codes, setCodes] = useState<Record<string, string>>(cfg.codes || {});
  const [dv, setDv] = useState<any>(cfg.datev || {});
  useEffect(() => { setStd(cfg.standard || "cn_cas"); setCodes(cfg.codes || {}); setDv(cfg.datev || {}); }, [cfg.standard, cfg.codes, cfg.datev]);
  const save = async () => {
    if (demo) { notify(t("演示模式不会真的修改")); return; }
    try { await insightsApi.voucherConfig({ standard: std, codes, datev: dv }); notify(t("已保存")); onSaved(); }
    catch (e: any) { notify(loadErrMsg(e) ? td(loadErrMsg(e)) : t("没有成功，请稍后再试")); }
  };
  const inp = { width: 110, height: 28, borderRadius: 8, border: "1px solid #d9d5e3", padding: "0 8px", fontFamily: "inherit" } as const;
  return <QsCard title={t("科目对照")} sub={t("出厂编码只是参考，请改成本企业科目表里的编码；待定科目永远没有编码（必须先选）")}>
    <QsFold label={t("展开科目对照")}>
      <div style={{ display: "flex", gap: 6, flexWrap: "wrap", margin: "6px 0 10px" }}>
        {(data.standards || []).map((s: any) => <QsBtn key={s.key} sm kind={s.key === std ? "pri" : undefined} onClick={() => setStd(s.key)}>{td(s.name)}</QsBtn>)}
      </div>
      {(data.accounts || []).filter((a: any) => a.key !== "suspense").map((a: any) => <div key={a.key}
        style={{ display: "flex", alignItems: "center", gap: 10, padding: "4px 0", fontSize: 13 }}>
        <span style={{ flex: "1 1 auto" }}>{td(a.name)}</span>
        <input value={codes[a.key] ?? ""} onChange={(e) => setCodes({ ...codes, [a.key]: e.target.value })} style={inp} aria-label={td(a.name)} />
      </div>)}
      <div style={{ fontSize: 12.5, color: "#8d8a99", margin: "10px 0 4px" }}>{t("DATEV（只在导出 DATEV 时用）：顾问号 / 客户号 / 财年开始（月日）/ 科目位数")}</div>
      <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
        {(["consultant", "client", "fy_start", "account_len"] as const).map((k) => <input key={k} value={String(dv[k] ?? "")} style={inp}
          onChange={(e) => setDv({ ...dv, [k]: e.target.value })} aria-label={k} />)}
      </div>
      <div style={{ marginTop: 10 }}><QsBtn sm kind="pri" onClick={() => void save()}>{t("保存科目对照")}</QsBtn></div>
    </QsFold>
  </QsCard>;
}

function VoucherSheet({ demo, v, accounts, notify, onClose }: {
  demo?: boolean; v: any; accounts: any[]; notify: (m: string) => void; onClose: (changed: boolean) => void;
}) {
  const [lines, setLines] = useState<any[]>((v.lines || []).map((l: any) => ({ ...l })));
  const [summary, setSummary] = useState<string>(v.summary || "");
  const [busy, setBusy] = useState(false);
  const dr = lines.filter((l) => l.side === "debit").reduce((s, l) => s + (Number(l.amount) || 0), 0);
  const cr = lines.filter((l) => l.side === "credit").reduce((s, l) => s + (Number(l.amount) || 0), 0);
  const editable = !v.hidden && v.status !== "discarded";
  const set = (i: number, k: string, val: string) => setLines(lines.map((l, j) => (j === i ? { ...l, [k]: val } : l)));
  const save = async () => {
    if (demo) { notify(t("演示模式不会真的修改")); return; }
    setBusy(true);
    try { await insightsApi.voucherEdit(v.id, lines, summary); notify(t("已保存")); onClose(true); }
    catch (e: any) { notify(loadErrMsg(e) ? td(loadErrMsg(e)) : t("没有成功，请稍后再试")); } finally { setBusy(false); }
  };
  const discard = async () => {
    if (!(await uiConfirm(t("放弃这张凭证草稿？放弃后同一张单据不会再自动起草。")))) return;
    if (demo) { notify(t("演示模式不会真的修改")); return; }
    try { await insightsApi.voucherDiscard(v.id); onClose(true); } catch (e: any) { notify(loadErrMsg(e) ? td(loadErrMsg(e)) : t("没有成功，请稍后再试")); }
  };
  const sel = { height: 30, borderRadius: 8, border: "1px solid #d9d5e3", padding: "0 6px", fontFamily: "inherit", fontSize: 13 } as const;
  return <QsModal width={680} label={t("凭证")} onClose={() => onClose(false)}
    top={<div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 10 }}>
      <b style={{ fontSize: 15 }}>{`${v.date || "—"} · ${td(v.source_label || "")}`}</b><QsX onClick={() => onClose(false)} /></div>}>
    <div style={{ display: "flex", flexDirection: "column", gap: 10, fontSize: 13 }}>
      {(v.notes || []).map((n: string) => <div key={n} style={{ color: "#b45309" }}>{td(n)}</div>)}
      <input value={summary} disabled={!editable} onChange={(e) => setSummary(e.target.value)} aria-label={t("摘要")}
        style={{ ...sel, width: "100%", padding: "0 10px" }} />
      {lines.map((l, i) => <div key={i} style={{ display: "flex", gap: 6, alignItems: "center", flexWrap: "wrap" }}>
        <select value={l.side} disabled={!editable} onChange={(e) => set(i, "side", e.target.value)} style={sel}>
          <option value="debit">{t("借")}</option><option value="credit">{t("贷")}</option></select>
        <select value={l.key} disabled={!editable} onChange={(e) => set(i, "key", e.target.value)} style={{ ...sel, flex: "1 1 200px" }}>
          {accounts.map((a: any) => <option key={a.key} value={a.key}>{td(a.name)}</option>)}</select>
        <input value={l.amount ?? ""} disabled={!editable} placeholder={v.hidden ? t("金额不显示") : ""} onChange={(e) => set(i, "amount", e.target.value)}
          style={{ ...sel, width: 110 }} aria-label={t("金额")} />
        <span style={{ color: "#8d8a99" }}>{l.aux || ""}</span>
      </div>)}
      {editable && <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
        <QsBtn sm onClick={() => setLines([...lines, { side: "debit", key: "exp_admin", amount: "", aux: "" }])}>{t("加一行")}</QsBtn>
        {lines.length > 2 && <QsBtn sm onClick={() => setLines(lines.slice(0, -1))}>{t("删最后一行")}</QsBtn>}
      </div>}
      <div style={{ color: Math.abs(dr - cr) < 0.005 ? "#15803d" : "#c2410c" }}>{tf("借方合计 {a} · 贷方合计 {b}", { a: dr.toFixed(2), b: cr.toFixed(2) })}</div>
      <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
        {editable && <QsBtn kind="pri" disabled={busy || Math.abs(dr - cr) >= 0.005} onClick={() => void save()}>{t("保存")}</QsBtn>}
        {v.status !== "discarded" && <QsBtn kind="danger" onClick={() => void discard()}>{t("放弃")}</QsBtn>}
      </div>
    </div>
  </QsModal>;
}
