// 收款对账：「渠道与数据」页的「收款对账」页签（只 2.0 外壳·老板 + 经理）。导入银行流水 / 微信账单 / 支付宝账单（不直连
// 银行）→ 当场和订单对一遍：分毫不差才自动配；「建议配对」「多个候选」要人点确认；配错可以取消。配上的电商订单含受管制
// 品类时订单金额不显示（后端判）。读接口失败分三态。不用原生 prompt / confirm / alert（取消配对走 uiConfirm）。流水金额
// 被隐藏（后端给 null）显示「—」；老板可按条删除一笔流水（对方户名的个人信息删除请求·uiConfirm）。
import { useCallback, useEffect, useRef, useState } from "react";
import { b6Api } from "./api";
import { uiConfirm } from "./confirm";
import { t, td, useLang } from "./i18n";
import { LoadFail, loadErrMsg } from "./panelState";
import SegSlide from "./SegSlide";
import { QsBtn, QsCard, QsPill, QsRow, QsSkelRow } from "./SysUI";

type Filter = "todo" | "matched" | "unmatched" | "all";
const SOURCES: Array<[string, string]> = [["bank", "银行流水"], ["wechat", "微信账单"], ["alipay", "支付宝账单"], ["other", "其它"]];
const STATUS: Record<string, string> = { matched: "已配上", suggested: "建议配对", ambiguous: "多个候选", partial: "部分付款",
  mismatch: "金额不符", unmatched: "没配上", skipped: "不参与（支出 / 退款 / 关闭）" };
const TONE: Record<string, "ok" | "bad" | "off" | "acc"> = { matched: "ok", suggested: "acc", ambiguous: "acc", partial: "bad", mismatch: "bad", unmatched: "off", skipped: "off" };
const TODO = new Set(["suggested", "ambiguous", "partial", "mismatch"]);
const DEMO = [{ id: 1, source: "wechat", time: Date.now() / 1000 - 3600, amount: "88.00", counterparty: "Ethan Clarke", status: "matched", rule: "ref", order_ref: "ecom:taobao:SO888888" },
  { id: 2, source: "bank", time: Date.now() / 1000 - 7200, amount: "1000.00", counterparty: "Maple Retail", status: "suggested", order_ref: "orders:SO-1", candidates: ["orders:SO-1"] }];

function when(ts?: number): string { if (!ts) return ""; try { return new Date(ts * 1000).toLocaleString(); } catch { return ""; } }
function refLabel(ref: string): string { const p = String(ref || "").split(":"); return p.length >= 2 ? p.slice(1).join(" · ") : ref; }

function amountText(v: unknown): string { return v === null || v === undefined || v === "" ? "—" : String(v); }

export default function ReconPanel({ demo, isBoss, notify }: { demo?: boolean; isBoss?: boolean; notify: (m: string) => void }) {
  useLang();
  const [items, setItems] = useState<any[] | null>(demo ? DEMO : null);
  const [err, setErr] = useState<any>(null);
  const [filter, setFilter] = useState<Filter>("todo");
  const [src, setSrc] = useState("bank");
  const [busy, setBusy] = useState(false);
  const fileRef = useRef<HTMLInputElement>(null);
  const load = useCallback(() => {
    if (demo) return;
    setErr(null);
    b6Api.reconTxns().then((r: any) => setItems(Array.isArray(r?.items) ? r.items : [])).catch((e: any) => setErr(e || {}));
  }, [demo]);
  useEffect(load, [load]);
  const upload = async (f: File | undefined) => {
    if (!f) return;
    if (demo) { notify(t("演示模式不会真的导入")); return; }
    setBusy(true);
    try {
      const r = await b6Api.reconImport(src, f);
      const c = r?.counts || {};
      notify(`${t("已导入")} ${r.txns} · ${t("已配上")} ${c.matched || 0} · ${t("要你确认")} ${(c.suggested || 0) + (c.ambiguous || 0) + (c.partial || 0) + (c.mismatch || 0)}`);
      load();
    } catch (e: any) { notify(loadErrMsg(e) ? td(loadErrMsg(e)) : t("没有成功，请稍后再试")); }
    finally { setBusy(false); if (fileRef.current) fileRef.current.value = ""; }
  };
  const setMatch = async (id: number, ref: string) => {
    if (!ref && !(await uiConfirm(t("取消这条流水的配对吗？")))) return;
    if (demo) { notify(t("演示模式不会真的修改")); return; }
    setBusy(true);
    try { await b6Api.reconMatch(id, ref); load(); }
    catch (e: any) { notify(loadErrMsg(e) ? td(loadErrMsg(e)) : t("没有成功，请稍后再试")); }
    finally { setBusy(false); }
  };
  const remove = async (id: number) => {
    if (!(await uiConfirm(t("删除这笔流水？金额、对方户名和备注会一起删掉，删了找不回来。")))) return;
    if (demo) { notify(t("演示模式不会真的修改")); return; }
    setBusy(true);
    try { const r = await b6Api.reconDelete(id); notify(r?.deleted ? t("已删除") : t("这一条已经不在了")); load(); }
    catch (e: any) { notify(loadErrMsg(e) ? td(loadErrMsg(e)) : t("没有成功，请稍后再试")); }
    finally { setBusy(false); }
  };
  if (err) return <QsCard title={t("收款对账")}>{err.status === 404
    ? <div style={{ color: "#c2410c", fontSize: 13.5 }}>{t("需要先升级服务端，才能在这里使用收款对账")}</div>
    : <LoadFail msg={loadErrMsg(err)} onRetry={load} />}</QsCard>;
  const shown = (items || []).filter((x) => filter === "all" ? true : filter === "todo" ? TODO.has(x.status) : filter === "matched" ? x.status === "matched" : x.status === "unmatched");
  return (<>
    <QsCard title={t("导入流水")} sub={t("只读你导出的文件，不连银行")}>
      <div style={{ display: "flex", gap: 6, flexWrap: "wrap", marginBottom: 10 }}>
        {SOURCES.map(([k, l]) => <QsBtn key={k} sm kind={k === src ? "pri" : undefined} onClick={() => setSrc(k)}>{t(l)}</QsBtn>)}
      </div>
      <div style={{ fontSize: 12.5, color: "#8d8a99", marginBottom: 10 }}>{t("只有金额分毫不差才会自动配上；单号对上但金额不同、或者有几个同额订单的，会列出来让你确认。")}</div>
      <input ref={fileRef} type="file" accept=".csv,.xlsx,.xlsm,.txt" style={{ display: "none" }} onChange={(e) => void upload(e.target.files?.[0])} />
      <QsBtn kind="pri" disabled={busy} onClick={() => fileRef.current?.click()}>{busy ? t("正在读取…") : t("选择流水文件")}</QsBtn>
    </QsCard>
    <QsCard title={t("收款对账")} action={<SegSlide size="sm" value={filter} onChange={setFilter}
      options={[["todo", t("要你确认")], ["matched", t("已配上")], ["unmatched", t("没配上")], ["all", t("全部")]]} />}>
      {items === null ? <QsSkelRow i={0} />
        : shown.length === 0 ? <div style={{ fontSize: 13.5, color: "#8d8a99" }}>{t("这一栏现在没有流水")}</div>
          : shown.map((x, i) => (
            <QsRow key={x.id} i={i} first={i === 0}
              title={<>{amountText(x.amount)} · {x.counterparty || t("（对方未知）")}<span style={{ marginLeft: 8 }}><QsPill tone={TONE[x.status] || "off"}>{t(STATUS[x.status] || x.status)}</QsPill></span></>}
              desc={`${when(x.time)} · ${t((SOURCES.find(([k]) => k === x.source) || ["", "其它"])[1])}${x.order_ref ? ` · ${t("订单")} ${refLabel(x.order_ref)}` : ""}${x.order_amount_hidden ? ` · ${t("金额不显示")}` : ""}`}
              right={<div style={{ display: "flex", gap: 6, flexWrap: "wrap", justifyContent: "flex-end" }}>
                {x.status === "suggested" && x.order_ref && <QsBtn sm kind="pri" disabled={busy} onClick={() => void setMatch(x.id, x.order_ref)}>{t("确认配对")}</QsBtn>}
                {x.status === "ambiguous" && (x.candidates || []).slice(0, 3).map((c: string) => (
                  <QsBtn sm key={c} disabled={busy} onClick={() => void setMatch(x.id, c)}>{refLabel(c)}</QsBtn>
                ))}
                {x.status === "matched" && <QsBtn sm disabled={busy} onClick={() => void setMatch(x.id, "")}>{t("取消配对")}</QsBtn>}
                {isBoss && <QsBtn sm kind="danger" disabled={busy} onClick={() => void remove(x.id)}>{t("删除")}</QsBtn>}
              </div>} />
          ))}
    </QsCard>
  </>);
}
