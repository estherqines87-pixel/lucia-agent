// 「经营提醒」页（只 2.0 外壳·老板 + 经理）：异常 / 补货 / 应收 / 比价四栏 + 导入导出文件 + 阈值 + 催收起草。判定全是后
// 端按公式算的（不调模型）；AI 只在后端把异常讲成人话。只提建议、只起草：不下采购单、不改价格金额、不写任何会计软件。读
// 接口失败分三态（404 = 需要升级服务端 / 其它 = LoadFail / 读到才显示）；不用原生 prompt / confirm / alert（删除走
// uiConfirm）。受管制品类的金额后端已经给 null，这里一律显示「金额不显示」。
import { useCallback, useEffect, useRef, useState } from "react";
import { uiConfirm } from "./confirm";
import { copyText } from "./copyText";
import { t, td, tf, useLang } from "./i18n";
import { insightsApi } from "./insightsApi";
import { LoadFail, loadErrMsg } from "./panelState";
import SegSlide from "./SegSlide";
import { QsBtn, QsCard, QsFold, QsModal, QsPill, QsRow, QsSkelRow, QsStat, QsX } from "./SysUI";

type Tab = "alerts" | "restock" | "ar" | "purchase";
const DATASETS: Array<[string, string]> = [["auto", "自动识别"], ["sales", "销售明细"], ["receivables", "应收余额"],
  ["inventory", "库存"], ["purchases", "采购记录"]];
const DATE_FMTS: Array<[string, string]> = [["auto", "自动"], ["dmy", "日/月/年"], ["mdy", "月/日/年"]];
const SRC_CN: Record<string, string> = {
  lucia_orders: "订单", ecom_orders: "电商订单", imported_sales: "导入的销售明细", recon_matched: "对账配上的收款",
  imported_receivables: "导入的应收余额", imported_inventory: "导入的库存", lucia_products: "产品库存",
  imported_purchases: "导入的采购记录", doc_records: "确认过的单据", bizview_orders: "其它系统的订单", bizview_receivables: "其它系统的应收",
};
const SEV: Record<string, [string, "bad" | "acc" | "off"]> = { high: ["高", "bad"], mid: ["中", "acc"], low: ["低", "off"] };
const PRI: Record<string, [string, "bad" | "acc" | "off"]> = { high: ["优先催", "bad"], mid: ["该催了", "acc"], low: ["先不急", "off"] };
const DUN_ST: Record<string, string> = { draft: "有稿未发", approval: "等审批", sent: "已发出", manual_sent: "已自己发出", failed: "发送失败", discarded: "已放弃" };
const LANGS: Array<["zh" | "en" | "ms", string]> = [["zh", "中文"], ["en", "English"], ["ms", "Bahasa Melayu"]];

const DEMO: any = {
  today: "2026-11-16", last_run_at: "2026-11-16T08:00:00", names_ok: true, unreadable: [], can_edit_cfg: true, auto_send: false,
  sources: { lucia_orders: 128, imported_sales: 860, recon_matched: 41, imported_inventory: 52 },
  alerts: [{ id: 1, kind: "silent", severity: "high", status: "open", title: "「华东客户」已经 30 天没下单（平时约每 7 天一单）",
    explain: "华东客户平时约每 7 天下一单，已经 30 天没动静了，值得问一句。", next: "让负责这个客户的销售问一句近况（是不是换了供应商、库存还够不够），必要时安排一次回访。" }],
  restock: { items: [{ item: "维C咀嚼片", stock: "50", in_transit: "0", daily_sales: "10.00", days_cover: "5", lead_days: 7,
    lead_from: "默认交期", safety: "70", safety_from: "7 天销量", suggest_qty: 370, order_by: "2026-11-16", urgency: "now", unit: "盒" }], note: "" },
  aging: { buckets: [{ bucket: "0-30", count: 3, amount: "5200.00" }, { bucket: "31-60", count: 1, amount: "800.00" },
    { bucket: "61-90", count: 0, amount: "0.00" }, { bucket: "90+", count: 1, amount: "1200.00" }],
    customers: [{ key: "华东客户", customer: "华东客户", total: "1200.00", hidden: false, max_days: 120, bucket: "90+", count: 1, priority: "high", refs: [] }] },
  purchases: { items: [{ item: "维C咀嚼片", currency: "", hidden: false, saving: "100.00",
    advice: "「便宜供应」最近单价 3.00，比常用的「常用供应」（3.50）便宜；按近 90 天 200 件算约省 100.00",
    suppliers: [{ supplier: "便宜供应", times: 1, last_price: "3.00", avg_lead_days: 12, qty_90d: "10" },
      { supplier: "常用供应", times: 2, last_price: "3.50", avg_lead_days: 5, qty_90d: "200" }] }] },
  dunning: { channel_ready: false, drafts: {} }, batches: [],
};

function money(v: unknown): string { return v === null || v === undefined || v === "" ? t("金额不显示") : String(v); }
function when(s?: string): string { if (!s) return ""; try { return new Date(s).toLocaleString(); } catch { return s; } }

export default function BizInsights({ demo, notify }: { demo?: boolean; isBoss?: boolean; notify: (m: string) => void; narrow?: boolean }) {
  useLang();
  const [data, setData] = useState<any>(demo ? DEMO : null);
  const [err, setErr] = useState<any>(null);
  const [tab, setTab] = useState<Tab>("alerts");
  const [ds, setDs] = useState("auto");
  const [dateFmt, setDateFmt] = useState("auto");   // D2-4：导入文件的日期格式（自动 / 日月年 / 月日年）
  const [busy, setBusy] = useState(false);
  const [dun, setDun] = useState<any>(null);
  const fileRef = useRef<HTMLInputElement>(null);
  const load = useCallback(() => {
    if (demo) return;
    setErr(null);
    insightsApi.overview().then(setData).catch((e: any) => setErr(e || {}));
  }, [demo]);
  useEffect(load, [load]);
  const fail = (e: any) => notify(loadErrMsg(e) ? td(loadErrMsg(e)) : t("没有成功，请稍后再试"));
  const upload = async (f?: File) => {
    if (!f) return;
    if (demo) { notify(t("演示模式不会真的导入")); return; }
    setBusy(true);
    try {
      const r = await insightsApi.importFile(ds, f, dateFmt);
      notify(tf("已导入「{x}」{n} 行（新增 {a}，重复 {b}）", { x: td(r.dataset_cn || ""), n: r.rows, a: r.added, b: r.duplicates })
        + (r?.date_format?.note ? " " + td(r.date_format.note) : ""));
      load();
    } catch (e: any) { fail(e); } finally { setBusy(false); if (fileRef.current) fileRef.current.value = ""; }
  };
  const delBatch = async (b: any) => {
    if (!(await uiConfirm(t("删除这一批导入？它的数据会一起从经营分析里删掉（不影响你的会计 / 进销存软件）。")))) return;
    if (demo) { notify(t("演示模式不会真的修改")); return; }
    try { await insightsApi.importDelete(b.id); load(); } catch (e: any) { fail(e); }
  };
  const runNow = async () => {
    if (demo) { notify(t("演示模式不会真的检查")); return; }
    try { const r = await insightsApi.run(); notify(td(r?.note || "")); } catch (e: any) { fail(e); }
  };
  const setStatus = async (a: any, status: string) => {
    if (demo) { notify(t("演示模式不会真的修改")); return; }
    try { await insightsApi.alertStatus(a.id, status); load(); } catch (e: any) { fail(e); }
  };

  if (err) return <QsCard title={t("经营提醒")}>{err.status === 404
    ? <div style={{ color: "#c2410c", fontSize: 13.5 }}>{t("需要先升级服务端，才能使用经营提醒")}</div>
    : err.status === 409 ? <div style={{ color: "#c2410c", fontSize: 13.5 }}>{td(loadErrMsg(err)) || t("经营提醒已关闭")}</div>
      : <LoadFail msg={loadErrMsg(err)} onRetry={load} />}</QsCard>;
  if (!data) return <QsCard title={t("经营提醒")}><QsSkelRow i={0} /><QsSkelRow i={1} /></QsCard>;

  const alerts: any[] = data.alerts || [];
  // （frontend Y2 / Y6）：催收状态读不到（后端回 null）≠ 没接邮箱 / 没有催收稿；没有数据 ≠ 没有问题
  const dunErr = !demo && data.dunning == null;
  const src: Record<string, number> = data.sources || {};
  const partial = (data.unreadable || []).length > 0;
  const noData = !Object.values(src).some((v) => !!v);
  const noStock = !src.imported_inventory && !src.lucia_products;
  const noAr = !src.imported_receivables && !src.bizview_receivables && !src.lucia_orders;
  const PARTIAL = t("有数据来源这次没读到（见上面的提示），这里可能不完整，先不要当成没有问题");
  const restock: any[] = data.restock?.items || [];
  const custs: any[] = data.aging?.customers || [];
  const buys: any[] = data.purchases?.items || [];
  const srcs = Object.entries(data.sources || {}).filter(([, n]) => Number(n) > 0);
  return (<div style={{ display: "flex", flexDirection: "column", gap: 18 }}>
    <QsCard title={t("数据来源")} sub={t("只读你导出的文件和系统里已有的数据，不连任何会计 / 进销存软件")}
      action={<QsBtn sm onClick={() => void runNow()}>{t("立即检查")}</QsBtn>}>
      <div style={{ fontSize: 13, color: "#55526a", lineHeight: 1.7 }}>
        {srcs.length ? srcs.map(([k, n]) => `${t(SRC_CN[k] || k)} ${n}`).join(" · ") : t("还没有可分析的数据：导入销售明细、应收余额、库存或采购记录后就能出结果")}
      </div>
      {(data.unreadable || []).length > 0 && <div style={{ fontSize: 12.5, color: "#b45309", marginTop: 6 }}>
        {t("这几样暂时读不到：")}{(data.unreadable || []).map((x: string) => td(x)).join("、")}</div>}
      {data.names_ok === false && <div style={{ fontSize: 12.5, color: "#b45309", marginTop: 6 }}>{t("暂时核对不了受管制品名单，涉及的金额与单价先一律不显示")}</div>}
      <div style={{ fontSize: 12.5, color: "#8d8a99", marginTop: 6 }}>
        {data.last_run_at ? tf("上次检查：{x}", { x: when(data.last_run_at) }) : t("第一次检查正在后台进行，稍后刷新就能看到异常")}</div>
      <div style={{ display: "flex", gap: 6, flexWrap: "wrap", margin: "12px 0 8px" }}>
        {DATASETS.map(([k, l]) => <QsBtn key={k} sm kind={k === ds ? "pri" : undefined} onClick={() => setDs(k)}>{t(l)}</QsBtn>)}
      </div>
      <div style={{ display: "flex", gap: 6, flexWrap: "wrap", alignItems: "center", margin: "0 0 10px" }}>
        <span style={{ fontSize: 12.5, color: "#8d8a99" }}>{t("日期格式")}</span>
        {DATE_FMTS.map(([k, l]) => <QsBtn key={k} sm kind={k === dateFmt ? "pri" : undefined} onClick={() => setDateFmt(k)}>{t(l)}</QsBtn>)}
        <span style={{ fontSize: 12.5, color: "#8d8a99" }}>{t("像 01/02/2026 这样的写法：自动判断不了时会请你选")}</span>
      </div>
      <input ref={fileRef} type="file" accept=".csv,.xlsx,.xlsm,.txt" style={{ display: "none" }} onChange={(e) => void upload(e.target.files?.[0])} />
      <QsBtn kind="pri" disabled={busy} onClick={() => fileRef.current?.click()}>{busy ? t("正在读取…") : t("导入导出文件")}</QsBtn>
      <div style={{ fontSize: 12.5, color: "#8d8a99", marginTop: 8 }}>{t("在用友、金蝶、管家婆等软件里导出 Excel / CSV（保留软件自带的列名）。库存和应收是某一刻的余额，新导入的会替换旧的。")}</div>
      {(data.batches || []).length > 0 && <QsFold label={tf("导入过的文件（{n}）", { n: data.batches.length })}>
        {data.batches.map((b: any, i: number) => <QsRow key={b.id} i={i} first={i === 0} title={`${td(b.dataset_cn)} · ${b.filename}`}
          desc={tf("{n} 行 · {x}", { n: b.rows, x: when(b.at) })} right={<QsBtn sm kind="danger" onClick={() => void delBatch(b)}>{t("删除")}</QsBtn>} />)}
      </QsFold>}
    </QsCard>

    <SegSlide value={tab} onChange={setTab} options={[["alerts", `${t("异常")} ${alerts.length || ""}`.trim()], ["restock", t("补货")],
      ["ar", t("应收")], ["purchase", t("比价")]]} />

    {tab === "alerts" && <QsCard title={t("经营异常")} sub={t("系统按公式算出、AI 用人话讲清楚；同一件事一段时间内只提醒一次")}>
      {alerts.length === 0 ? <div style={{ fontSize: 13.5, color: "#8d8a99" }}>{!data.last_run_at ? t("第一次检查还没跑完")
        : partial ? PARTIAL : noData ? t("还没有可以检查的数据：导入销售明细、应收或库存，或在 Lucia 里有订单之后，才查得出异常")
          : t("这次检查没有发现异常")}</div>
        : alerts.map((a, i) => <QsRow key={a.id} i={i} first={i === 0} title={td(a.title)}
          tag={<span style={{ marginLeft: 8 }}><QsPill tone={(SEV[a.severity] || SEV.low)[1]}>{t((SEV[a.severity] || SEV.low)[0])}</QsPill></span>}
          desc={td(a.explain || "")} why={a.next ? `${t("建议：")}${td(a.next)}` : undefined}
          right={<div style={{ display: "flex", gap: 6 }}>
            <QsBtn sm onClick={() => void setStatus(a, "done")}>{t("已处理")}</QsBtn>
            <QsBtn sm onClick={() => void setStatus(a, "dismissed")}>{t("忽略")}</QsBtn></div>} />)}
    </QsCard>}

    {tab === "restock" && <QsCard title={t("补货建议")} sub={t("只是建议：下采购单仍要人，系统不会自己下单")}>
      {data.restock?.note && <div style={{ fontSize: 13, color: "#b45309", marginBottom: 8 }}>{td(data.restock.note)}</div>}
      {restock.length === 0 ? (!data.restock?.note && <div style={{ fontSize: 13.5, color: "#8d8a99" }}>{partial ? PARTIAL
        : noStock ? t("还没有库存数据：导入库存表（或在 Lucia 里有在售产品的库存）之后，才能给补货建议")
          : t("按现在的销售速度，最近 7 天内没有需要补的货")}</div>)
        : restock.map((r, i) => <QsRow key={`${r.item}${i}`} i={i} first={i === 0} title={r.item}
          tag={<span style={{ marginLeft: 8 }}><QsPill tone={r.urgency === "now" ? "bad" : "acc"}>{r.urgency === "now" ? t("现在就该下单") : t("快到了")}</QsPill></span>}
          desc={tf("库存 {a} · 在途 {b} · 每天约卖 {c} · 还能卖约 {n} 天", { a: r.stock, b: r.in_transit, c: r.daily_sales, n: r.days_cover })}
          why={tf("建议补 {a}{u} · 最晚 {b} 下单 · 交期 {c} 天（{d}）· 安全库存 {e}（{f}）",
            { a: r.suggest_qty, u: r.unit || "", b: r.order_by, c: r.lead_days, d: td(r.lead_from), e: r.safety, f: td(r.safety_from) })} />)}
    </QsCard>}

    {tab === "ar" && <QsCard title={t("应收账龄")} sub={t("默认只起草催收消息；发出去前要你确认，碰到要审批的内容先走审批")}>
      {!(custs.length === 0 && (noAr || partial)) && <div style={{ display: "flex", gap: 10, flexWrap: "wrap", marginBottom: 12 }}>
        {(data.aging?.buckets || []).map((b: any) => <QsStat key={b.bucket} value={money(b.amount)}
          label={tf("{x} 天 · {n} 笔", { x: b.bucket, n: b.count })} tone={b.bucket === "90+" && b.count ? "bad" : ""} />)}
      </div>}
      {custs.length === 0 ? <div style={{ fontSize: 13.5, color: "#8d8a99" }}>{partial ? PARTIAL
        : noAr ? t("还没有应收数据：导入应收余额表（或在 Lucia 里有订单）之后，才看得到账龄") : t("现在没有未结清的应收")}</div>
        : custs.map((c, i) => {
          const d = dunErr ? undefined : data.dunning?.drafts?.[c.key];
          return <QsRow key={c.key} i={i} first={i === 0} title={c.customer}
            tag={<span style={{ marginLeft: 8 }}><QsPill tone={(PRI[c.priority] || PRI.low)[1]}>{t((PRI[c.priority] || PRI.low)[0])}</QsPill></span>}
            desc={tf("{n} 笔 · 最久 {d} 天 · 合计 {a}", { n: c.count, d: c.max_days, a: money(c.total) })}
            why={dunErr ? t("催收状态暂时读不到") : d ? `${t(DUN_ST[d.status] || d.status)}${d.ticket ? tf("（审批单 #{n}）", { n: d.ticket }) : ""}` : undefined}
            right={!dunErr && (c.priority !== "low" || d) ? <QsBtn sm kind={d ? undefined : "pri"} onClick={() => setDun({ key: c.key, customer: c.customer, id: d?.id })}>
              {d ? t("打开催收稿") : t("起草催收")}</QsBtn> : undefined} />;
        })}
      {dunErr ? <LoadFail onRetry={load}
        msg={t("催收状态暂时读不到：哪些客户已经有催收稿、在等审批或已经发出，现在显示不出来。读到之前先不要起草，免得重复催。")} />
        : <>
          <div style={{ fontSize: 12.5, color: "#8d8a99", marginTop: 8 }}>{data.dunning?.channel_ready ? t("本企业已接入邮箱：确认后可以直接发出")
            : t("本企业还没接入邮箱：起草后复制内容自己发给客户，发完点「我已发出」")}</div>
          {data.auto_send && <div style={{ fontSize: 12.5, color: "#8d8a99", marginTop: 4 }}>{autoSendNote(data.dunning)}</div>}
        </>}
    </QsCard>}

    {tab === "purchase" && <QsCard title={t("采购比价")} sub={t("同一商品不同供应商的单价与交期；只给建议，下单仍要人")}>
      {buys.length === 0 ? <div style={{ fontSize: 13.5, color: "#8d8a99" }}>{t("还没有两家以上供应商都供过的商品：导入采购记录或确认过的进项发票后就能比")}</div>
        : buys.map((p, i) => <QsRow key={`${p.item}${i}`} i={i} first={i === 0} title={`${p.item}${p.currency ? ` · ${p.currency}` : ""}`}
          desc={p.advice ? td(p.advice) : undefined}>
          <div style={{ fontSize: 12.5, color: "#55526a", marginTop: 4, lineHeight: 1.7 }}>
            {(p.suppliers || []).map((s: any) => <div key={s.supplier}>{tf("{s}：最近单价 {p} · 平均交期 {l} 天 · 近 90 天 {q} 件 · 买过 {n} 次",
              { s: s.supplier, p: p.hidden ? t("价格不显示") : (s.last_price ?? "—"), l: s.avg_lead_days ?? "—", q: s.qty_90d, n: s.times })}</div>)}
          </div>
        </QsRow>)}
    </QsCard>}

    <Thresholds demo={demo} canEdit={!!data.can_edit_cfg} notify={notify} />
    {dun && <DunningSheet demo={demo} item={dun} channelReady={!!data.dunning?.channel_ready} notify={notify}
      onClose={(changed) => { setDun(null); if (changed) load(); }} />}
  </div>);
}

// D3-2：自动发送催收邮件（出厂开）此刻的状态——照实说：没接邮箱不会发 / 还在首封提醒后的 24 小时里 / 已在自动发
function autoSendNote(dunning: any): string {
  const off = t("不想自动发：到「员工与权限」的权限开关里关掉「自动发送催收消息」");
  if (!dunning?.channel_ready) return `${t("自动发送催收邮件开着，但本企业还没接入邮箱，所以不会自动发")} · ${off}`;
  const st = dunning?.auto_state || {};
  const dt = st.data;      // F3（R-1）：应收数据太旧 / 判断不了新旧 → 自动催收先停着（怕催到已经付了款的客户）
  if (dt?.stale && dt.source && dt.source !== "none") {
    return `${dt.age_days == null ? t("自动发送催收邮件开着，但应收数据的更新时间读不到，所以先不自动发；重新导入应收余额表后自动继续")
      : tf("自动发送催收邮件开着，但应收数据已经 {n} 天没更新（超过 {d} 天），所以先不自动发；更新应收数据后自动继续", { n: dt.age_days, d: dt.max_days })} · ${off}`;
  }
  if (st.waiting) {
    return `${tf("自动发送催收邮件已开：首封最早在 {x} 之后发出，在那之前关掉一封都不会发", { x: new Date(st.send_after).toLocaleString() })} · ${off}`;
  }
  if (!st.notice_at) return `${t("自动发送催收邮件已开：只发给你们亲手发过一次催收邮件的客户，第一封发出前会提前 24 小时告诉老板")} · ${off}`;
  return `${t("自动发送催收邮件已开：逾期又没催过的客户会自动发，金额达到大额审批线的先等老板审批")} · ${off}`;
}

function Thresholds({ demo, canEdit, notify }: { demo?: boolean; canEdit: boolean; notify: (m: string) => void }) {
  const [rows, setRows] = useState<any[] | null>(null);
  const [err, setErr] = useState<any>(null);
  const [edit, setEdit] = useState<Record<string, string>>({});
  const [log, setLog] = useState<any[]>([]);      // D3-1：改动记录（谁 · 哪几项 · 从多少到多少）
  const load = useCallback(() => {
    if (demo) { setRows([]); return; }
    setErr(null);
    insightsApi.config().then((r: any) => { setRows(Array.isArray(r?.params) ? r.params : []); setLog(Array.isArray(r?.log) ? r.log : []); })
      .catch((e: any) => setErr(e || {}));
  }, [demo]);
  useEffect(load, [load]);
  const save = async () => {
    const params: Record<string, number | null> = {};
    for (const [k, v] of Object.entries(edit)) params[k] = v.trim() === "" ? null : Number(v);
    try {
      const r = await insightsApi.configSave(params);
      setRows(r.params || []); setEdit({}); if (Array.isArray(r?.log)) setLog(r.log);
      notify(t("已保存"));
    }
    catch (e: any) { notify(loadErrMsg(e) ? td(loadErrMsg(e)) : t("没有成功，请稍后再试")); }
  };
  return <QsCard title={t("提醒的阈值")} sub={canEdit ? t("老板和经理都能改，只能在平台给的范围里调严或调松；留空 = 回到默认。经理改了会告诉老板") : t("只有老板和经理能改")}>
    {err ? <LoadFail msg={loadErrMsg(err)} onRetry={load} /> : rows === null ? <QsSkelRow i={0} /> :
      <QsFold label={t("展开看全部阈值")}>
        {rows.map((p: any) => <div key={p.key} style={{ display: "flex", alignItems: "center", gap: 10, padding: "6px 0", fontSize: 13 }}>
          <span style={{ flex: "1 1 auto", color: "#2a2733" }}>{td(p.name)}</span>
          <span style={{ color: "#8d8a99", fontSize: 12 }}>{tf("范围 {a}–{b}", { a: p.min, b: p.max })}</span>
          <input type="number" disabled={!canEdit} value={edit[p.key] ?? String(p.value)} min={p.min} max={p.max}
            onChange={(e) => setEdit({ ...edit, [p.key]: e.target.value })}
            style={{ width: 90, height: 28, borderRadius: 8, border: "1px solid #d9d5e3", padding: "0 8px", fontFamily: "inherit" }} />
        </div>)}
        {canEdit && <div style={{ marginTop: 8 }}><QsBtn sm kind="pri" disabled={!Object.keys(edit).length} onClick={() => void save()}>{t("保存阈值")}</QsBtn></div>}
        {log.length > 0 && <div style={{ marginTop: 12, fontSize: 12.5, color: "#6b6877" }}>
          <div style={{ marginBottom: 4, color: "#2a2733" }}>{t("改动记录")}</div>
          {log.slice(0, 10).map((x: any, i: number) => <div key={i} style={{ padding: "3px 0" }}>
            {String(x.at || "").slice(0, 16).replace("T", " ")} · {x.by ? td(String(x.by)) : t("未署名")}{x.role === "manager" ? `（${t("经理")}）` : x.role === "boss" ? `（${t("老板")}）` : ""}：
            {(x.changes || []).map((c: any) => `${td(String(c.name || ""))} ${c.from} → ${c.to}`).join("；")}
          </div>)}
        </div>}
      </QsFold>}
  </QsCard>;
}

function DunningSheet({ demo, item, channelReady, notify, onClose }: {
  demo?: boolean; item: { key: string; customer: string; id?: number }; channelReady: boolean; notify: (m: string) => void;
  onClose: (changed: boolean) => void;
}) {
  const [d, setD] = useState<any>(null);
  const [lang, setLang] = useState<"zh" | "en" | "ms">("zh");
  const [subject, setSubject] = useState("");
  const [text, setText] = useState("");
  const [to, setTo] = useState("");
  const [card, setCard] = useState<any>(null);
  const [busy, setBusy] = useState(false);
  const [changed, setChanged] = useState(false);
  // F3（frontend Y2）：已有催收稿却没读到 ≠ 从没起草过——读取失败显示「暂时读不到 + 重试」，不出「起草」按钮（免得再起一份、再催一次）
  const [loadErr, setLoadErr] = useState<any>(null);
  const [loading, setLoading] = useState(!demo && !!item.id);
  const take = (x: any) => { setD(x); setSubject(x?.subject || ""); setText(x?.text || ""); if (x?.lang) setLang(x.lang); };
  const fetchDraft = useCallback(() => {
    if (demo || !item.id) return;
    setLoadErr(null); setLoading(true);
    insightsApi.dunningGet(item.id).then((r: any) => take(r.draft)).catch((e: any) => setLoadErr(e || {}))
      .finally(() => setLoading(false));
  }, [demo, item.id]);
  useEffect(fetchDraft, [fetchDraft]);
  const err = (e: any) => notify(loadErrMsg(e) ? td(loadErrMsg(e)) : t("没有成功，请稍后再试"));
  const draft = async () => {
    if (demo) { notify(t("演示模式不会真的起草")); return; }
    setBusy(true);
    try { const r = await insightsApi.dunningDraft(item.key, lang); take(r.draft); setChanged(true); setCard(null); }
    catch (e: any) { err(e); } finally { setBusy(false); }
  };
  const saveEdit = async () => {
    if (!d) return null;
    if (subject === d.subject && text === d.text) return d;
    const r = await insightsApi.dunningEdit(d.id, subject, text);
    take(r.draft); setChanged(true);
    return r.draft;
  };
  const preview = async () => {
    setBusy(true);
    try { const cur = await saveEdit(); if (!cur) return; setCard(await insightsApi.dunningPreview(cur.id, to.trim())); }
    catch (e: any) { err(e); } finally { setBusy(false); }
  };
  const send = async () => {
    if (!card || !d) return;
    setBusy(true);
    try {
      const r = await insightsApi.dunningSend(d.id, card.to, card.token);
      notify(td(r?.note || "")); setChanged(true);
      if (r?.status === "sent" || r?.status === "approval") onClose(true);
    } catch (e: any) { err(e); } finally { setBusy(false); }
  };
  const markSent = async () => {
    if (!d || !(await uiConfirm(t("确认你已经自己把这条消息发给客户了？系统只记一笔，不会发任何东西。")))) return;
    try { await saveEdit(); await insightsApi.dunningMarkSent(d.id); notify(t("已记下")); onClose(true); } catch (e: any) { err(e); }
  };
  const discard = async () => {
    if (!d || !(await uiConfirm(t("放弃这份催收稿？")))) return;
    try { await insightsApi.dunningDiscard(d.id); onClose(true); } catch (e: any) { err(e); }
  };
  const copy = async () => {
    notify((await copyText(`${subject}\n\n${text}`)) ? t("已复制") : t("复制没成功，请手动选中复制"));
  };
  const box = { width: "100%", borderRadius: 10, border: "1px solid #d9d5e3", padding: "8px 10px", fontFamily: "inherit", fontSize: 13.5 } as const;
  const sendable = d && ["draft", "approval", "failed"].includes(d.status);
  return <QsModal width={620} label={t("催收消息")} onClose={() => onClose(changed)}
    top={<div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 10 }}>
      <b style={{ fontSize: 15 }}>{tf("给「{x}」的催收消息", { x: item.customer })}</b><QsX onClick={() => onClose(changed)} /></div>}>
    {loadErr ? <LoadFail onRetry={fetchDraft}
      msg={loadErrMsg(loadErr) || t("这份催收稿暂时读不到（它可能在等审批或已经发出）。请重试；读到之前先不要重新起草，免得重复催。")} />
      : loading ? <QsSkelRow i={0} /> :
    <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
      <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap" }}>
        <SegSlide size="sm" value={lang} onChange={setLang} options={LANGS.map(([k, l]) => [k, l])} />
        <QsBtn sm kind={d ? undefined : "pri"} disabled={busy} onClick={() => void draft()}>{d ? t("按这个语言重新起草") : t("起草（按积分）")}</QsBtn>
      </div>
      <div style={{ fontSize: 12.5, color: "#8d8a99" }}>{t("金额和天数都来自系统数据；AI 不会答应折扣、减免或延期。写得不合格时自动换成固定模板。")}</div>
      {d && <>
        {d.status && d.status !== "draft" && <div style={{ fontSize: 13, color: "#b45309" }}>{t(DUN_ST[d.status] || d.status)}</div>}
        <input value={subject} disabled={!sendable} onChange={(e) => { setSubject(e.target.value); setCard(null); }} style={box} aria-label={t("主题")} />
        <textarea value={text} disabled={!sendable} rows={9} onChange={(e) => { setText(e.target.value); setCard(null); }} style={box} aria-label={t("正文")} />
        {sendable && <>
          {channelReady ? <input value={to} placeholder={t("客户的邮箱（一次填一个）")} onChange={(e) => { setTo(e.target.value); setCard(null); }} style={box} />
            : <div style={{ fontSize: 13, color: "#b45309" }}>{t("本企业还没接入邮箱：复制内容自己发给客户，发完点「我已发出」")}</div>}
          {card && <div style={{ border: "1px solid #e4e0ee", borderRadius: 12, padding: 12, fontSize: 13, background: "#faf9fc" }}>
            <div><b>{t("收件人")}</b> {card.to}</div>
            <div style={{ marginTop: 4 }}><b>{t("主题")}</b> {card.subject}</div>
            <div style={{ marginTop: 6, whiteSpace: "pre-wrap" }}>{card.body}</div>
            {card.risk?.hit && <div style={{ color: "#b45309", marginTop: 6 }}>{t("这封里有需要审批的内容，点发送会先提交审批单，批准后再发")}</div>}
            {card.rx_blocked && <div style={{ color: "#c2410c", marginTop: 6 }}>{t("稿子里有受管制品类的名字和数字，依规不能发出")}</div>}
          </div>}
          <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
            {channelReady && !card && <QsBtn kind="pri" disabled={busy || !to.trim()} onClick={() => void preview()}>{t("看确认卡")}</QsBtn>}
            {channelReady && card && <QsBtn kind="pri" disabled={busy || card.rx_blocked} onClick={() => void send()}>{t("确认发送")}</QsBtn>}
            <QsBtn onClick={() => void copy()}>{t("复制内容")}</QsBtn>
            <QsBtn onClick={() => void markSent()}>{t("我已发出")}</QsBtn>
            <QsBtn kind="danger" onClick={() => void discard()}>{t("放弃")}</QsBtn>
          </div>
        </>}
      </>}
    </div>}
  </QsModal>;
}
