// 单据识别（只做 2.0 外壳）。发票 / 送货单 / 快递单 / 对账单 / 名片 / 营业执照：拍照或扫描上传 → AI 同事拆好字段 → **标
// 黄的逐个核对**（勾「已核对」或改正）→ 确认后才入台账。确认按钮在还有标黄 / 缺必填时不可点；后端也硬校验（409 逐个说清
// 楚）——界面只是先把规矩摆出来。页面规矩：读接口三态（404 需要升级 / 其它 LoadFail / 读到才显示）；确认用 uiConfirm；不
// 用原生弹框；受管制品类的金额只读显示占位。
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import AiNote from "./AiNote";   // AI 产出页下面那一行「AI 同事可能会出错，重要信息请核对。」
import { uiConfirm } from "./confirm";
import { docApi, type DocField, type DocRecord, type DocType } from "./docApi";
import { t, td, useLang, tn } from "./i18n";
import { groupByDay, hm, QsDay, toDate } from "./listKit";
import { LoadFail, loadErrMsg } from "./panelState";
import { QsBtn, QsCard, QsPill, QsRow, QsSkelRow } from "./SysUI";

const YELLOW = "#fff59d";
const ENGINE: Record<string, string> = { local: "本机识别", cloud: "云端看图" };
const LEDGER: Record<string, string> = { written: "已记进飞书台账", skipped: "已保存（没接飞书台账）", failed: "已保存（写飞书台账没成功）",
  no_perm: "已保存（没有写飞书台账的权限）" };

const DEMO_TYPES: DocType[] = [{ key: "invoice", label: "发票", ledger: "发票台账", items: [],
  fields: [{ key: "invoice_no", label: "发票号码", kind: "invoice_no", required: true },
    { key: "seller_name", label: "销售方名称", kind: "text", required: true }, { key: "total", label: "价税合计", kind: "amount", required: true }] }];
const DEMO_REC: DocRecord = { id: 1, doc_type: "invoice", label: "发票", status: "pending", engine: "local", check: 1, ledger: "",
  source: "INV-2026-001.jpg", created_at: new Date().toISOString(), decided_at: "", readable: true, notes: [],
  result: { doc_type: "invoice", label: "发票", handwritten: false, check: 1, missing_required: 0, items: [], fields: [
    { key: "invoice_no", label: "发票号码", kind: "invoice_no", required: true, value: "12345678", status: "ok", why: "" },
    { key: "seller_name", label: "销售方名称", kind: "text", required: true, value: "ACME Sdn Bhd", status: "check", why: "和原图上认出的字对不上" },
    { key: "total", label: "价税合计", kind: "amount", required: true, value: "113.00", status: "ok", why: "" }] } };

function whyText(why: string): string {
  return (why || "").split("；").filter(Boolean).map((w) => td(w)).join(t("；"));
}

function Detail({ rec, onDone, notify, demo, narrow }: { rec: DocRecord; onDone: () => void; notify: (m: string) => void;
  demo?: boolean; narrow?: boolean }) {
  const fields: DocField[] = rec.result?.fields || [];
  const [vals, setVals] = useState<Record<string, string>>(() => Object.fromEntries(fields.map((f) => [f.key, f.value || ""])));
  const [ok, setOk] = useState<Record<string, boolean>>({});
  const [items, setItems] = useState<string[][]>(() => (rec.result?.items || []).map((r) => r.cells.map((c) => c.value || "")));
  const [itemsTouched, setItemsTouched] = useState(false);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const pending = rec.status === "pending";

  const open = fields.filter((f) => {
    if (f.masked) return false;
    const changed = (vals[f.key] ?? "") !== (f.value || "");
    if (f.status === "check" && !ok[f.key] && !changed) return true;
    return f.required && !(vals[f.key] || "").trim();
  });
  const itemsOpen = !itemsTouched && (rec.result?.items || []).some((r) => r.cells.some((c) => c.status === "check"));
  const canConfirm = pending && !busy && open.length === 0 && !itemsOpen;

  const submit = async () => {
    if (demo) { notify(t("演示模式下不会真的执行")); return; }
    if (!canConfirm) return;
    if (!(await uiConfirm(t("确认这份单据的字段都核对过了？确认后会记进台账。")))) return;
    setBusy(true); setErr("");
    const edits: Record<string, string> = {};
    for (const f of fields) if (!f.masked && (vals[f.key] ?? "") !== (f.value || "")) edits[f.key] = vals[f.key] ?? "";
    try {
      const r: any = await docApi.confirm(rec.id, { edits, confirmed: Object.keys(ok).filter((k) => ok[k]),
        items: itemsTouched || (rec.result?.items || []).length ? items : null });
      notify(td(String(r?.message || "")) || t("已确认"));
      onDone();
    } catch (e: any) { setErr(td(String(e?.detail || "")) || t("操作没成功，请稍后再试")); }
    finally { setBusy(false); }
  };
  const drop = async () => {
    if (demo) { notify(t("演示模式下不会真的执行")); return; }
    if (!(await uiConfirm(t("放弃这份单据？识别出的内容会删掉，不会入台账。")))) return;
    setBusy(true);
    try { await docApi.discard(rec.id); notify(t("已放弃")); onDone(); }
    catch (e: any) { setErr(td(String(e?.detail || "")) || t("操作没成功，请稍后再试")); }
    finally { setBusy(false); }
  };

  const itemHead = (rec.result?.items?.[0]?.cells || []).map((c) => c.label);
  return (
    <div style={{ display: "flex", flexDirection: narrow ? "column" : "row", gap: 18, alignItems: "flex-start", marginTop: 6 }}>
      <div style={{ flex: narrow ? "1 1 auto" : "0 0 42%", minWidth: 0, width: narrow ? "100%" : undefined }}>
        {rec.preview_png_b64
          ? <img src={`data:image/png;base64,${rec.preview_png_b64}`} alt={t("原图")}
              style={{ width: "100%", borderRadius: 14, border: "1px solid #ece9f2", background: "#fafafa" }} />
          : <div className="qs-note">{pending ? t("这份没有预览图") : t("确认或放弃后预览图已删除")}</div>}
        {(rec.notes || []).map((n, i) => <div key={i} className="qs-note">{td(n)}</div>)}
        {rec.result?.handwritten && <div className="qs-note">{t("这是手写单据：所有字段都先标黄，请逐个核对。")}</div>}
      </div>
      <div style={{ flex: "1 1 auto", minWidth: 0, width: "100%" }}>
        {fields.map((f) => {
          const yellow = pending && f.status === "check" && !ok[f.key] && (vals[f.key] ?? "") === (f.value || "");
          const missingReq = pending && f.required && !(vals[f.key] || "").trim();
          return (
            <div key={f.key} style={{ padding: "8px 10px", borderRadius: 12, marginBottom: 6,
              background: yellow ? YELLOW : missingReq ? "#fdeaea" : "transparent" }}>
              <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                <label style={{ flex: "0 0 132px", fontSize: 13, color: "#5b5866" }} htmlFor={`df-${rec.id}-${f.key}`}>
                  {td(f.label)}{f.required ? " *" : ""}
                </label>
                <input id={`df-${rec.id}-${f.key}`} value={vals[f.key] ?? ""} disabled={!pending || !!f.masked || busy}
                  placeholder={f.status === "missing" ? t("图上没有") : ""}
                  onChange={(e) => setVals((v) => ({ ...v, [f.key]: e.target.value }))}
                  style={{ flex: "1 1 160px", minWidth: 0, height: 32, padding: "0 10px", borderRadius: 9, fontSize: 14,
                    border: "1px solid #d9d5e3", background: f.masked ? "#f4f3f7" : "#fff", fontFamily: "inherit" }} />
                {pending && f.status === "check" && !f.masked && (
                  <label style={{ fontSize: 12.5, display: "inline-flex", alignItems: "center", gap: 4, cursor: "pointer" }}>
                    <input type="checkbox" checked={!!ok[f.key]} disabled={busy}
                      onChange={(e) => setOk((o) => ({ ...o, [f.key]: e.target.checked }))} />
                    {t("已核对，没问题")}
                  </label>
                )}
              </div>
              {pending && f.status === "check" && f.why && <div style={{ fontSize: 12.5, color: "#8a6d00", marginTop: 4 }}>{whyText(f.why)}</div>}
              {missingReq && <div style={{ fontSize: 12.5, color: "#b42318", marginTop: 4 }}>{t("必填项，请补上")}</div>}
              {f.masked && <div style={{ fontSize: 12.5, color: "#5b5866", marginTop: 4 }}>{t("涉及受管制品类，金额依规不显示、不入台账")}</div>}
            </div>
          );
        })}
        {itemHead.length > 0 && (
          <div style={{ overflowX: "auto", marginTop: 8 }}>
            <div className="qs-note">{t("明细（核对后保存即视为已确认）")}</div>
            <table style={{ borderCollapse: "collapse", fontSize: 13, minWidth: "100%" }}>
              <thead><tr>{itemHead.map((h, j) => <th key={j} style={{ textAlign: "left", padding: "4px 6px", color: "#5b5866", fontWeight: 500 }}>{td(h)}</th>)}</tr></thead>
              <tbody>{(rec.result?.items || []).map((r, i) => (
                <tr key={i}>{r.cells.map((c, j) => (
                  <td key={j} style={{ padding: 2 }}>
                    <input value={items[i]?.[j] ?? ""} disabled={!pending || !!c.masked || busy}
                      onChange={(e) => { setItemsTouched(true); setItems((all) => all.map((row, ii) => ii !== i ? row : row.map((x, jj) => jj === j ? e.target.value : x))); }}
                      style={{ width: "100%", minWidth: 64, height: 28, padding: "0 6px", borderRadius: 7, border: "1px solid #e1dde8", fontSize: 13,
                        background: pending && c.status === "check" && !itemsTouched ? YELLOW : c.masked ? "#f4f3f7" : "#fff", fontFamily: "inherit" }} />
                  </td>
                ))}</tr>
              ))}</tbody>
            </table>
          </div>
        )}
        {err && <div role="alert" style={{ color: "#b42318", fontSize: 13, margin: "8px 0" }}>{err}</div>}
        {pending ? (
          <div style={{ display: "flex", gap: 10, alignItems: "center", flexWrap: "wrap", marginTop: 10 }}>
            <QsBtn kind="pri" disabled={!canConfirm} onClick={submit}>{t("确认并入台账")}</QsBtn>
            <QsBtn disabled={busy} onClick={drop}>{t("放弃这份")}</QsBtn>
            {!canConfirm && !busy && <span style={{ fontSize: 12.5, color: "#8a6d00" }}>
              {open.length ? `${t("还有")} ${open.length} ${t("个字段要核对或补上")}` : itemsOpen ? t("明细里有标黄的格子，请核对") : ""}
            </span>}
          </div>
        ) : <div className="qs-note">{rec.status === "confirmed" ? t(LEDGER[rec.ledger] || "已确认") : t("已放弃")}</div>}
        <AiNote color="#8a8597" style={{ textAlign: "left", marginTop: 10 }} />
      </div>
    </div>
  );
}

export default function DocExtractPanel({ demo, notify, narrow }: { demo?: boolean; notify: (m: string) => void; narrow?: boolean }) {
  useLang();
  const [types, setTypes] = useState<DocType[]>(demo ? DEMO_TYPES : []);
  const [enabled, setEnabled] = useState(true);
  const [kind, setKind] = useState("invoice");
  const [hand, setHand] = useState(false);
  const [rows, setRows] = useState<DocRecord[]>(demo ? [DEMO_REC] : []);
  const [done, setDone] = useState<DocRecord[]>([]);
  const [ls, setLs] = useState<"loading" | "ok" | "old" | "err">(demo ? "ok" : "loading");
  const [err, setErr] = useState("");
  const [open, setOpen] = useState<DocRecord | null>(demo ? DEMO_REC : null);
  const [busy, setBusy] = useState(false);
  const fileRef = useRef<HTMLInputElement | null>(null);

  const load = useCallback(async () => {
    if (demo) return;
    try {
      const tp = await docApi.types();
      setTypes(tp.types || []); setEnabled(!!tp.enabled);
      if (tp.enabled) {
        const [p, c] = await Promise.all([docApi.list("pending"), docApi.list("confirmed")]);
        setRows(p.items || []); setDone((c.items || []).slice(0, 10));
      }
      setLs("ok");
    } catch (e: any) { setLs(e?.status === 404 ? "old" : "err"); setErr(loadErrMsg(e)); }
  }, [demo]);
  useEffect(() => { void load(); }, [load]);

  const pick = async (f: File | undefined) => {
    if (!f) return;
    if (demo) { notify(t("演示模式下不会真的执行")); return; }
    setBusy(true);
    try {
      const rec = await docApi.extract(f, kind, hand);
      setOpen(rec);
      notify(rec.check ? `${t("识别好了，有")} ${rec.check} ${t("处标黄要核对")}` : t("识别好了，请核对后确认"));
      void load();
    } catch (e: any) { notify(td(String(e?.detail || "")) || t("没识别成功，请稍后再试")); }
    finally { setBusy(false); if (fileRef.current) fileRef.current.value = ""; }
  };
  const view = async (r: DocRecord) => {
    if (demo) { setOpen(DEMO_REC); return; }
    try { setOpen(await docApi.get(r.id)); } catch (e: any) { notify(td(String(e?.detail || "")) || t("暂时读不到，请稍后再试")); }
  };
  const label = useMemo(() => Object.fromEntries(types.map((x) => [x.key, x.label])), [types]);

  return (<>
    <QsCard title={t("单据识别")} sub={t("拍照或扫描上传，AI 同事拆好字段；标黄的是拿不准的，核对确认后才会入台账")}>
      {ls === "loading" ? [0, 1].map((i) => <QsSkelRow key={i} i={i} />)
        : ls === "old" ? <div className="qs-note">{t("需要升级服务端后才能使用单据识别")}</div>
        : ls === "err" ? <LoadFail msg={err} onRetry={() => { setLs("loading"); void load(); }} color="var(--qs-warn)" />
        : !enabled ? <div className="qs-note">{t("老板已在「权限开关」里关闭了「单据与表格识别」，暂时用不了。")}</div>
        : (<>
          <div style={{ display: "flex", gap: 8, flexWrap: "wrap", margin: "4px 0 10px" }} role="radiogroup" aria-label={t("单据类型")}>
            {types.map((x) => (
              <button key={x.key} type="button" role="radio" aria-checked={kind === x.key} onClick={() => setKind(x.key)}
                className={`qs-btn sm${kind === x.key ? " pri" : ""}`}>{td(x.label)}</button>
            ))}
          </div>
          <div style={{ display: "flex", gap: 12, alignItems: "center", flexWrap: "wrap" }}>
            <label style={{ fontSize: 13, display: "inline-flex", alignItems: "center", gap: 6, cursor: "pointer" }}>
              <input type="checkbox" checked={hand} onChange={(e) => setHand(e.target.checked)} />{t("手写单据（所有字段先标黄）")}
            </label>
            <input ref={fileRef} type="file" accept="image/*,.pdf,.heic,.heif" style={{ display: "none" }}
              onChange={(e) => void pick(e.target.files?.[0])} />
            <QsBtn kind="pri" disabled={busy} onClick={() => fileRef.current?.click()}>{busy ? t("正在识别…") : t("上传单据")}</QsBtn>
          </div>
          {busy && <div className="qs-note">{t("第一次使用要加载本机识别模型，可能要一两分钟，请别关页面。")}</div>}
          <div className="qs-note">{t("资料优先在这台服务器上识别；只有老板开了「资料云端看图」且不是机密时才会交云端。")}</div>
        </>)}
    </QsCard>
    {ls === "ok" && enabled && (
      <QsCard title={t("待确认")} sub={rows.length ? `${tn(rows.length, "份")}` : undefined}>
        {!rows.length ? <div className="qs-note">{t("没有待确认的单据。")}</div>
          : groupByDay(rows, (r) => r.created_at).map((g) => (
            <section key={g.key}>
              <QsDay label={g.label} n={g.rows.length} />
              {g.rows.map((r, i) => (
                <QsRow key={r.id} i={i} first={i === 0} go onClick={() => void view(r)}
                  title={`${td(label[r.doc_type] || r.label)} · ${r.source || t("未命名")}`}
                  desc={[hm(toDate(r.created_at)), t(ENGINE[r.engine] || "识别"), r.readable ? "" : t("内容读不出来了")].filter(Boolean).join(" · ")}
                  right={r.check ? <QsPill tone="acc">{`${r.check} ${t("处待核对")}`}</QsPill> : <QsPill tone="ok">{t("可确认")}</QsPill>} />
              ))}
            </section>
          ))}
      </QsCard>
    )}
    {open && (
      <QsCard title={`${td(label[open.doc_type] || open.label)} · ${open.source || t("未命名")}`}
        action={<QsBtn sm onClick={() => setOpen(null)}>{t("收起")}</QsBtn>}>
        <Detail key={open.id} rec={open} demo={demo} notify={notify} narrow={narrow}
          onDone={() => { setOpen(null); void load(); }} />
      </QsCard>
    )}
    {ls === "ok" && enabled && done.length > 0 && (
      <QsCard title={t("最近确认")}>
        {done.map((r, i) => (
          <QsRow key={r.id} i={i} first={i === 0} title={`${td(label[r.doc_type] || r.label)} · ${r.source || t("未命名")}`}
            desc={[hm(toDate(r.decided_at || r.created_at)), t(LEDGER[r.ledger] || "已确认")].join(" · ")} />
        ))}
      </QsCard>
    )}
  </>);
}
