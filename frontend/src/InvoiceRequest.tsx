// 申请开票——「我的积分 → 充值 → 充值记录 → 申请开票」打开的浮层，以及「开票记录」小卡。服务方给客户开票：客户只填抬头 /
// 税号 / 类型 / 接收邮箱 / 备注，金额由服务端按订单实付算；服务方财务先批、老板再批，开好后这里能下载发票文件。可以存成
// 默认开票信息，并打开「以后充值到账自动申请开票」（仍要服务方两道审批）。
import { useCallback, useEffect, useState } from "react";
import { downloadAuthed } from "./api";
import { commerceApi, type PayOrder } from "./commerceApi";
import { t, td, tf, useLang } from "./i18n";
import { LoadFail, loadErrMsg } from "./panelState";
import { QsBtn, QsModal, QsPill, QsX, mountOverlay } from "./SysUI";

const KINDS: Array<[string, string]> = [["normal", "增值税普通发票"], ["special", "增值税专用发票"], ["receipt", "收据（海外客户）"]];
const ST_TONE: Record<string, "ok" | "off" | "acc" | "bad"> = { requested: "acc", finance_approved: "acc", approved: "acc", issued: "ok", rejected: "bad" };

export function openInvoiceRequest(order: PayOrder, toast?: (s: string) => void) {
  mountOverlay((close) => <InvoiceDialog close={close} order={order} toast={toast} />);
}

const inputStyle = { width: "100%", boxSizing: "border-box" as const, padding: "9px 12px", borderRadius: 10, border: "1px solid var(--qs-line2)",
  background: "#fff", color: "var(--qs-ink)", fontSize: 13.5, fontFamily: "inherit", outline: "none" };

function InvoiceDialog({ close, order, toast }: { close: () => void; order: PayOrder; toast?: (s: string) => void }) {
  useLang();
  const [f, setF] = useState({ title: "", tax_no: "", kind: "normal", email: "", note: "" });
  const [saveDefault, setSaveDefault] = useState(true);
  const [auto, setAuto] = useState(false);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  useEffect(() => {
    void (async () => {
      try {
        const p: any = await commerceApi.invoiceProfileGet();
        if (p && !p.outdated) { setF((x) => ({ ...x, title: p.title || "", tax_no: p.tax_no || "", kind: p.kind || "normal", email: p.email || "" })); setAuto(!!p.auto_request); }
      } catch { /* 读不到默认抬头就空着让老板填 */ }
    })();
  }, []);
  const submit = async () => {
    if (busy) return;
    if (!f.title.trim()) { setErr(t("请填写发票抬头")); return; }
    setBusy(true); setErr("");
    try {
      if (saveDefault) await commerceApi.invoiceProfileSave({ title: f.title, tax_no: f.tax_no, kind: f.kind, email: f.email, auto_request: auto });
      await commerceApi.invoiceRequest({ order_no: order.order_no, ...f });
      toast?.(t("开票申请已提交，服务方审批后开具"));
      close();
    } catch (e: any) { setErr(e?.detail ? td(e.detail) : t("提交没成功，请稍后再试")); }
    finally { setBusy(false); }
  };
  const row = (label: string, el: any) => <label style={{ display: "block", marginBottom: 10 }}><div style={{ fontSize: 12.5, color: "var(--qs-ink2)", marginBottom: 4 }}>{label}</div>{el}</label>;
  return (
    <QsModal onClose={close} width={480} label={t("申请开票")}>
      <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", marginBottom: 10 }}>
        <div style={{ fontSize: 17, fontWeight: 650 }}>{t("申请开票")}</div><QsX onClick={close} />
      </div>
      <div className="qs-note" style={{ paddingTop: 0 }}>{tf("订单 {x}，开票金额按实际支付金额计算。", { x: order.order_no })} {order.amount_text}</div>
      {row(t("发票抬头"), <input style={inputStyle} value={f.title} onChange={(e) => setF({ ...f, title: e.target.value })} maxLength={120} />)}
      {row(t("发票类型"), <select style={inputStyle} value={f.kind} onChange={(e) => setF({ ...f, kind: e.target.value })}>
        {KINDS.map(([k, l]) => <option key={k} value={k}>{t(l)}</option>)}</select>)}
      {row(t("税号（专用发票必填）"), <input style={inputStyle} value={f.tax_no} onChange={(e) => setF({ ...f, tax_no: e.target.value })} maxLength={40} />)}
      {row(t("接收邮箱（选填）"), <input style={inputStyle} value={f.email} onChange={(e) => setF({ ...f, email: e.target.value })} maxLength={120} />)}
      {row(t("备注（选填）"), <input style={inputStyle} value={f.note} onChange={(e) => setF({ ...f, note: e.target.value })} maxLength={200} />)}
      <div className="qs-note" style={{ paddingTop: 0 }}>{t("请只填写开票需要的公司信息，不要填写客户资料、手机号等个人信息。")}</div>
      <label style={{ display: "flex", gap: 8, alignItems: "center", fontSize: 13.5, marginBottom: 6 }}>
        <input type="checkbox" checked={saveDefault} onChange={(e) => setSaveDefault(e.target.checked)} />{t("保存为默认开票信息")}</label>
      <label style={{ display: "flex", gap: 8, alignItems: "center", fontSize: 13.5, opacity: saveDefault ? 1 : .5 }}>
        <input type="checkbox" disabled={!saveDefault} checked={auto} onChange={(e) => setAuto(e.target.checked)} />{t("以后充值到账自动申请开票（仍需服务方审批）")}</label>
      {err && <div role="alert" style={{ color: "var(--qs-warn)", marginTop: 10 }}>{err}</div>}
      <div style={{ display: "flex", gap: 8, marginTop: 14 }}>
        <QsBtn kind="pri" disabled={busy} onClick={submit}>{busy ? t("提交中…") : t("提交申请")}</QsBtn>
        <QsBtn onClick={close}>{t("取消")}</QsBtn>
      </div>
    </QsModal>
  );
}

/** 开票记录（充值浮层底部）：状态 + 已开票的下载。读不到如实说（404＝服务端还没这组接口 → 不显示）。 */
export function InvoiceList({ toast }: { toast?: (s: string) => void }) {
  useLang();
  const [rows, setRows] = useState<any[] | null>(null);
  const [fail, setFail] = useState<string | null>(null);
  const load = useCallback(async () => {
    try { const r = await commerceApi.invoiceList(); setRows(r.invoices || []); setFail(null); }
    catch (e: any) { if (e?.status === 404) setRows([]); else setFail(loadErrMsg(e)); }
  }, []);
  useEffect(() => { void load(); }, [load]);
  if (fail !== null) return <LoadFail msg={fail} onRetry={() => { setFail(null); void load(); }} color="var(--qs-warn)" />;
  if (!rows || !rows.length) return null;
  return (
    <div style={{ marginTop: 12, borderTop: "1px solid var(--qs-line)", paddingTop: 10 }}>
      <div style={{ fontWeight: 600, marginBottom: 6 }}>{t("开票记录")}</div>
      {rows.slice(0, 10).map((r) => (
        <div key={r.id} style={{ display: "flex", alignItems: "center", gap: 10, padding: "6px 0", fontSize: 13.5, flexWrap: "wrap" }}>
          <span style={{ flex: "1 1 180px", minWidth: 0 }}>{td(String(r.title || ""))} <span style={{ color: "var(--qs-ink3)" }}>{r.order_no}</span></span>
          <QsPill tone={ST_TONE[r.status] || "off"}>{t(String(r.status_text || r.status))}</QsPill>
          {r.status === "rejected" && r.reject_reason && <span style={{ color: "var(--qs-ink3)" }}>{td(String(r.reject_reason))}</span>}
          {r.status === "issued" && r.has_file && <QsBtn sm onClick={() => { void downloadAuthed(`/api/dashboard/invoices/${r.id}/file`, `invoice-${r.id}`).catch(() => toast?.(t("下载失败，请稍后再试"))); }}>{t("下载发票")}</QsBtn>}
        </div>))}
    </div>
  );
}
