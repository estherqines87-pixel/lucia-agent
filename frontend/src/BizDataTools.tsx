// 数据中枢：「业务全景」里的几块——字段映射（含企业自定义属性筛选）/ 跨系统报表 / 数据体检。全部建在业务视图上、只读；字
// 段映射只有老板 / 有导入授权的管理员能确认（再验身·withReauth），AI 建议只是建议。挂载点：业务全景页（C1）——本文件导出
// 整块 <BizDataTools/> 与三个具名组件。读接口失败三态：404 = 需要升级服务端 / 其它（含 503 暂不可用）= LoadFail 带后端
// 说明 / 读到才显示——读不到绝不显示成「没有数据」。不用原生 prompt / confirm / alert（输入用应用内输入框·确认用
// uiConfirm）。
import { type CSSProperties, useCallback, useEffect, useState } from "react";
import { datahubApi, downloadAuthed } from "./api";
import { uiConfirm } from "./confirm";
import { colon, getLang, t, td, tf, useLang } from "./i18n";
import { LoadFail, loadErrMsg } from "./panelState";
import SegSlide from "./SegSlide";
import { QsBtn, QsCard, QsPill, QsRow, QsSkelRow } from "./SysUI";

type Notify = (m: string) => void;
type Props = { demo?: boolean; isBoss?: boolean; notify: Notify; onOpenEntity?: (id: number) => void };

const MUTED = "#8d8a99";
const WARN = "#c2410c";
const INPUT: CSSProperties = { height: 30, borderRadius: 8, border: "1px solid #d9d5e3", padding: "0 8px", fontSize: 13, fontFamily: "inherit", background: "#fff", color: "#2a2733", maxWidth: 220 };

function errText(e: any): string { return loadErrMsg(e) ? td(loadErrMsg(e)) : t("没有成功，请稍后再试"); }

function Unavailable({ err, what, onRetry }: { err: any; what: string; onRetry: () => void }) {
  if (err?.status === 404) return <div style={{ color: WARN, fontSize: 13.5 }}>{tf("需要先升级服务端，才能在这里使用{x}", { x: t(what) })}</div>;
  return <LoadFail msg={loadErrMsg(err)} onRetry={onRetry} />;
}

// ── C12-1 字段映射 ─────────────────────────────────────────────────────────
type FieldTab = "pending" | "mapped" | "custom";
const DEMO_FIELDS = {
  items: [
    { id: 1, status: "pending", source: "crm:hubspot", source_label: "CRM（HubSpot）", raw_field: "客户星级", kinds: ["customer"], kinds_cn: ["客户"], shapes: ["短文字"], seen: 128,
      suggestion: { kind: "map", target: "tier", target_label: "客户等级", why: "星级就是客户等级", label: "" } },
    { id: 2, status: "pending", source: "erp:kingdee", source_label: "进销存 / 财务（金蝶）", raw_field: "内部备注2", kinds: ["order"], kinds_cn: ["订单"], shapes: ["文字·约30字"], seen: 40,
      suggestion: { kind: "custom", target: "custom", target_label: "", why: "企业自己的备注", label: "内部备注" } },
    { id: 3, status: "mapped", source: "erp:kingdee", source_label: "进销存 / 财务（金蝶）", raw_field: "客户级别", kinds: ["customer"], kinds_cn: ["客户"], shapes: ["短文字"], seen: 300, target: "tier", target_label: "客户等级" },
  ],
  catalog: { customer: [{ key: "tier", label: "客户等级" }, { key: "segment", label: "客户分类" }], order: [{ key: "status", label: "订单状态" }] },
  counts: { pending: 2, mapped: 1, custom: 0 }, can_edit: true, suggest_on: true,
};

export function FieldMappingPanel({ demo, notify }: Props) {
  useLang();
  const [data, setData] = useState<any>(demo ? DEMO_FIELDS : null);
  const [err, setErr] = useState<any>(null);
  const [tab, setTab] = useState<FieldTab>("pending");
  const [busy, setBusy] = useState(false);
  const [edit, setEdit] = useState<{ id: number; mode: "map" | "custom"; value: string } | null>(null);
  const load = useCallback(() => {
    if (demo) return;
    setErr(null);
    datahubApi.fields().then((r: any) => setData(r && Array.isArray(r.items) ? r : { items: [], catalog: {}, counts: {} })).catch((e: any) => setErr(e || {}));
  }, [demo]);
  useEffect(load, [load]);
  const decide = async (id: number, action: "map" | "custom" | "reset", target?: string, label?: string) => {
    if (action === "reset" && !(await uiConfirm(t("把这个字段改回待确认？已经按它整理的数据不受影响，之后连接器会照旧按自定义字段写进来。")))) return;
    if (demo) { notify(t("演示模式不会真的修改")); return; }
    setBusy(true);
    try { await datahubApi.fieldDecide(id, action, target, label); setEdit(null); notify(t("已保存")); load(); }
    catch (e: any) { notify(errText(e)); }
    finally { setBusy(false); }
  };
  const suggestNow = async () => {
    if (demo) { notify(t("演示模式不会真的整理")); return; }
    setBusy(true);
    try { const r = await datahubApi.fieldsSuggest(); notify(r?.started ? t("已在后台整理，过一会儿刷新就能看到建议") : td(r?.message || "")); }
    catch (e: any) { notify(errText(e)); }
    finally { setBusy(false); }
  };
  if (err) return <QsCard title={t("字段映射")}><Unavailable err={err} what="字段映射" onRetry={load} /></QsCard>;
  if (data === null) return <QsCard title={t("字段映射")}><QsSkelRow i={0} /></QsCard>;
  const items: any[] = (data.items || []).filter((x: any) => x.status === tab);
  const canEdit = !!data.can_edit;
  const optionsFor = (kinds: string[]): Array<{ key: string; label: string }> => {
    const cat = data.catalog || {};
    const ks = kinds && kinds.length ? kinds : Object.keys(cat);
    const seen = new Set<string>();
    const out: Array<{ key: string; label: string }> = [];
    ks.forEach((k) => (cat[k] || []).forEach((o: any) => { if (!seen.has(o.key)) { seen.add(o.key); out.push(o); } }));
    return out;
  };
  const sugText = (s: any): string => {
    if (!s) return "";
    if (s.kind === "map") return tf("AI 建议：对到「{x}」", { x: td(s.target_label || s.target) }) + (s.why ? ` · ${td(s.why)}` : "");
    if (s.kind === "custom") return tf("AI 建议：保留为自定义属性「{x}」", { x: td(s.label || "") }) + (s.why ? ` · ${td(s.why)}` : "");
    return t("AI 拿不准，请你来定");
  };
  return (<>
    <QsCard title={t("字段映射")} sub={t("外部系统里企业自己加的字段：对到统一字段，或保留为企业自定义属性。AI 只给建议，确认后才生效。")}
      action={<SegSlide size="sm" value={tab} onChange={setTab}
        options={[["pending", `${t("待确认")} ${data.counts?.pending ?? 0}`], ["mapped", `${t("已映射")} ${data.counts?.mapped ?? 0}`], ["custom", `${t("保留为自定义")} ${data.counts?.custom ?? 0}`]]} />}>
      {canEdit && data.suggest_on && tab === "pending" && <div style={{ marginBottom: 10 }}>
        <QsBtn sm disabled={busy} onClick={() => void suggestNow()}>{t("现在整理一遍")}</QsBtn>
        <span style={{ fontSize: 12.5, color: MUTED, marginLeft: 8 }}>{t("只把字段名和去掉具体数字、联系方式的样本特征发给 AI，按积分扣、每天有上限")}</span>
      </div>}
      {!canEdit && <div style={{ fontSize: 12.5, color: MUTED, marginBottom: 10 }}>{t("只有老板和有「导入」授权的管理员能确认映射")}</div>}
      {items.length === 0 ? <div style={{ fontSize: 13.5, color: MUTED }}>{t("这一栏现在没有字段")}</div>
        : items.map((x, i) => (
          <QsRow key={x.id} i={i} first={i === 0}
            title={<>{td(x.raw_field)}<span style={{ marginLeft: 8 }}><QsPill tone="off">{td(x.source_label)}</QsPill></span>
              {x.status === "mapped" && <span style={{ marginLeft: 6 }}><QsPill tone="ok">{tf("→ {x}", { x: td(x.target_label || x.target) })}</QsPill></span>}
              {x.status === "custom" && <span style={{ marginLeft: 6 }}><QsPill tone="acc">{tf("自定义属性「{x}」", { x: td(x.label || x.raw_field) })}</QsPill></span>}</>}
            desc={[(x.kinds_cn || []).map((k: string) => td(k)).join(" / "), (x.shapes || []).map((s: string) => td(s)).join(" / "),
              tf("出现过 {n} 次", { n: x.seen || 0 }), x.status === "pending" ? sugText(x.suggestion) : ""].filter(Boolean).join(" · ")}
            right={canEdit ? <div style={{ display: "flex", gap: 6, flexWrap: "wrap", justifyContent: "flex-end", alignItems: "center" }}>
              {edit && edit.id === x.id ? (<>
                {edit.mode === "map"
                  ? <select style={INPUT} value={edit.value} onChange={(e) => setEdit({ ...edit, value: e.target.value })} aria-label={t("统一字段")}>
                    <option value="">{t("选一个统一字段")}</option>
                    {optionsFor(x.kinds).map((o) => <option key={o.key} value={o.key}>{td(o.label)}</option>)}
                  </select>
                  : <input style={INPUT} maxLength={20} value={edit.value} placeholder={t("显示名")} aria-label={t("显示名")}
                    onChange={(e) => setEdit({ ...edit, value: e.target.value })} />}
                <QsBtn sm kind="pri" disabled={busy || (edit.mode === "map" && !edit.value)}
                  onClick={() => void decide(x.id, edit.mode, edit.mode === "map" ? edit.value : undefined, edit.mode === "custom" ? edit.value : undefined)}>{t("确认")}</QsBtn>
                <QsBtn sm onClick={() => setEdit(null)}>{t("取消")}</QsBtn>
              </>) : x.status === "pending" ? (<>
                {x.suggestion?.kind === "map" && <QsBtn sm kind="pri" disabled={busy} onClick={() => void decide(x.id, "map", x.suggestion.target)}>{t("采用建议")}</QsBtn>}
                {x.suggestion?.kind === "custom" && <QsBtn sm kind="pri" disabled={busy} onClick={() => void decide(x.id, "custom", undefined, x.suggestion.label || x.raw_field)}>{t("采用建议")}</QsBtn>}
                <QsBtn sm disabled={busy} onClick={() => setEdit({ id: x.id, mode: "map", value: "" })}>{t("选统一字段")}</QsBtn>
                <QsBtn sm disabled={busy} onClick={() => setEdit({ id: x.id, mode: "custom", value: x.raw_field })}>{t("保留为自定义")}</QsBtn>
              </>) : <QsBtn sm disabled={busy} onClick={() => void decide(x.id, "reset")}>{t("改回待确认")}</QsBtn>}
            </div> : undefined} />
        ))}
    </QsCard>
    {tab === "custom" && <CustomAttrFilter demo={demo} notify={notify} />}
  </>);
}

function CustomAttrFilter({ demo, notify }: { demo?: boolean; notify: Notify }) {
  useLang();
  const [attrs, setAttrs] = useState<any[] | null>(demo ? [] : null);
  const [err, setErr] = useState<any>(null);
  const [sel, setSel] = useState<number | null>(null);
  const [q, setQ] = useState("");
  const [res, setRes] = useState<any>(null);
  const [busy, setBusy] = useState(false);
  const load = useCallback(() => {
    if (demo) return;
    setErr(null);
    datahubApi.customAttrs().then((r: any) => setAttrs(Array.isArray(r?.items) ? r.items : [])).catch((e: any) => setErr(e || {}));
  }, [demo]);
  useEffect(load, [load]);
  const run = async (id: number, value: string) => {
    setBusy(true);
    try { setRes(await datahubApi.customAttrValues(id, value)); }
    catch (e: any) { notify(errText(e)); }
    finally { setBusy(false); }
  };
  if (err) return <QsCard title={t("按自定义属性筛选")}><Unavailable err={err} what="按自定义属性筛选" onRetry={load} /></QsCard>;
  if (attrs === null) return <QsCard title={t("按自定义属性筛选")}><QsSkelRow i={0} /></QsCard>;
  return (
    <QsCard title={t("按自定义属性筛选")} sub={t("只有老板和经理能看；金额类属性在受管制品上一律不显示")}>
      {attrs.length === 0 ? <div style={{ fontSize: 13.5, color: MUTED }}>{t("还没有保留为自定义的属性")}</div> : (<>
        <div style={{ display: "flex", gap: 6, flexWrap: "wrap", marginBottom: 10 }}>
          {attrs.map((a) => <QsBtn key={a.id} sm kind={sel === a.id ? "pri" : undefined} onClick={() => { setSel(a.id); setQ(""); void run(a.id, ""); }}>{td(a.label)}</QsBtn>)}
        </div>
        {sel !== null && <div style={{ display: "flex", gap: 6, alignItems: "center", marginBottom: 10 }}>
          <input style={INPUT} value={q} maxLength={60} placeholder={t("输入取值里的几个字")} aria-label={t("取值")} onChange={(e) => setQ(e.target.value)}
            onKeyDown={(e) => { if (e.key === "Enter" && sel !== null) void run(sel, q); }} />
          <QsBtn sm disabled={busy} onClick={() => sel !== null && void run(sel, q)}>{t("筛选")}</QsBtn>
        </div>}
        {res && <>
          {res.truncated && <div style={{ fontSize: 12.5, color: WARN, marginBottom: 6 }}>{t("数据太多，只统计了前一部分")}</div>}
          {!res.items && (res.values || []).map((v: any, i: number) => (
            <QsRow key={`${v.value}-${i}`} i={i} first={i === 0} title={td(v.value)} right={<span style={{ color: MUTED, fontSize: 13 }}>{tf("{n} 条", { n: v.count })}</span>}
              onClick={() => { setQ(String(v.value)); if (sel !== null) void run(sel, String(v.value)); }} />))}
          {res.items && (res.items.length === 0 ? <div style={{ fontSize: 13.5, color: MUTED }}>{t("没有取值里含这几个字的记录")}</div>
            : res.items.map((x: any, i: number) => (
              <QsRow key={`${x.entity_id}-${i}`} i={i} first={i === 0} title={td(x.name)} desc={`${td(x.kind_cn)} · ${x.value === null ? t("依规不显示") : td(String(x.value))}`} />)))}
        </>}
      </>)}
    </QsCard>
  );
}

// ── C12-3 跨系统报表 ───────────────────────────────────────────────────────
const DEMO_REPORT = { id: "ar_aging", title: "按主体 / 币种的应收账龄", columns: ["主体", "币种", "未到期金额", "1–30 天金额", "31–60 天金额", "61–90 天金额", "90 天以上金额", "没标日期金额", "合计金额", "张数", "依规不计金额的张数"],
  rows: [["中国公司", "CNY", 12000, 3000, 0, 800, 0, 0, 15800, 9, 0], ["马来西亚公司", "MYR", 4000, 0, 1200, 0, 600, 0, 5800, 5, 1]],
  notes: ["有多种币种：按币种分开列，没设汇率不做换算、不相加。"] };
const REPORT_IDS = ["ar_aging", "channel_activity", "funnel", "freshness"];
const FILTERABLE = new Set(["ar_aging", "funnel"]);

function cellText(v: any): string {
  if (v === null || v === undefined || v === "") return "—";
  if (typeof v === "number") return v.toLocaleString(undefined, { maximumFractionDigits: 2 });
  return td(String(v));
}

export function BizReportsPanel({ demo, notify }: Props) {
  useLang();
  const [list, setList] = useState<any[] | null>(demo ? REPORT_IDS.map((id) => ({ id, title: id === "ar_aging" ? "按主体 / 币种的应收账龄" : id, desc: "" })) : null);
  const [listErr, setListErr] = useState<any>(null);
  const [rid, setRid] = useState("ar_aging");
  const [le, setLe] = useState("");
  const [rep, setRep] = useState<any>(demo ? DEMO_REPORT : null);
  const [err, setErr] = useState<any>(null);
  const [mask, setMask] = useState(false);
  const [busy, setBusy] = useState(false);
  const loadList = useCallback(() => {
    if (demo) return;
    setListErr(null);
    datahubApi.reports().then((r: any) => setList(Array.isArray(r?.items) ? r.items : [])).catch((e: any) => setListErr(e || {}));
  }, [demo]);
  useEffect(loadList, [loadList]);
  const load = useCallback((id: string, entity: string) => {
    if (demo) return;
    setErr(null); setRep(null);
    datahubApi.report(id, entity).then((r: any) => setRep(r || null)).catch((e: any) => setErr(e || {}));
  }, [demo]);
  useEffect(() => { load(rid, ""); }, [load, rid]);
  const scan = async () => {
    if (demo) { notify(t("演示模式不会真的统计")); return; }
    setBusy(true);
    try { const r = await datahubApi.scanNow(); notify(r?.started ? t("已在后台统计，过几分钟刷新就能看到") : t("正在统计中，请稍后刷新")); }
    catch (e: any) { notify(errText(e)); }
    finally { setBusy(false); }
  };
  const download = async (fmt: "xlsx" | "csv") => {
    if (demo) { notify(t("演示模式不会真的导出")); return; }
    setBusy(true);
    try { await downloadAuthed(datahubApi.reportExportPath(rid, fmt, FILTERABLE.has(rid) ? le : "", mask, getLang()), `${rid}.${fmt}`); }
    catch (e: any) { notify(e?.status === 409 ? t("这张报表这会儿导出不了（可能是读不到受管制品名单），请稍后再试") : errText(e)); }
    finally { setBusy(false); }
  };
  if (listErr) return <QsCard title={t("跨系统报表")}><Unavailable err={listErr} what="跨系统报表" onRetry={loadList} /></QsCard>;
  if (list === null) return <QsCard title={t("跨系统报表")}><QsSkelRow i={0} /></QsCard>;
  const cur = list.find((x) => x.id === rid);
  return (
    <QsCard title={t("跨系统报表")} sub={cur?.desc ? td(cur.desc) : undefined}>
      <div style={{ display: "flex", gap: 6, flexWrap: "wrap", marginBottom: 12 }}>
        {list.map((x) => <QsBtn key={x.id} sm kind={x.id === rid ? "pri" : undefined} onClick={() => { setRid(x.id); setLe(""); }}>{td(x.title)}</QsBtn>)}
      </div>
      <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center", marginBottom: 12 }}>
        {FILTERABLE.has(rid) && <>
          <input style={INPUT} value={le} maxLength={80} placeholder={t("所属主体（可不填）")} aria-label={t("所属主体")} onChange={(e) => setLe(e.target.value)}
            onKeyDown={(e) => { if (e.key === "Enter") load(rid, le); }} />
          <QsBtn sm disabled={busy} onClick={() => load(rid, le)}>{t("筛选")}</QsBtn>
        </>}
        {(rid === "channel_activity" || rid === "freshness") && <QsBtn sm disabled={busy} onClick={() => void scan()}>{t("现在统计")}</QsBtn>}
        <label style={{ fontSize: 13, color: MUTED, display: "inline-flex", alignItems: "center", gap: 4 }}>
          <input type="checkbox" checked={mask} onChange={(e) => setMask(e.target.checked)} />{t("导出时手机号、证件号打码")}
        </label>
        <QsBtn sm disabled={busy || !rep || !(rep.rows || []).length} onClick={() => void download("xlsx")}>{t("导出 Excel")}</QsBtn>
        <QsBtn sm disabled={busy || !rep || !(rep.rows || []).length} onClick={() => void download("csv")}>{t("导出 CSV")}</QsBtn>
      </div>
      {err ? <Unavailable err={err} what="跨系统报表" onRetry={() => load(rid, le)} />
        : rep === null ? <QsSkelRow i={0} />
          : <>
            {(rep.rows || []).length === 0
              ? <div style={{ fontSize: 13.5, color: rep.withheld || rep.unavailable ? WARN : MUTED }}>{rep.pending || rep.withheld || rep.unavailable ? "" : t("这张报表现在没有数据")}</div>
              : <div style={{ overflowX: "auto" }}>
                <table style={{ borderCollapse: "collapse", fontSize: 13, minWidth: "100%" }}>
                  <thead><tr>{(rep.columns || []).map((c: string, i: number) => (
                    <th key={i} style={{ textAlign: i < 2 ? "left" : "right", padding: "6px 8px", borderBottom: "1px solid #e6e3ee", color: MUTED, fontWeight: 500, whiteSpace: "nowrap" }}>{td(c)}</th>))}</tr></thead>
                  <tbody>{(rep.rows || []).map((r: any[], i: number) => (
                    <tr key={i}>{r.map((v, j) => (
                      <td key={j} style={{ textAlign: typeof v === "number" ? "right" : "left", padding: "6px 8px", borderBottom: "1px solid #f1eff6", whiteSpace: "nowrap" }}>{cellText(v)}</td>))}</tr>))}
                  </tbody>
                </table>
              </div>}
            {(rep.notes || []).map((n: string, i: number) => <div key={i} style={{ fontSize: 12.5, color: rep.withheld || rep.unavailable ? WARN : MUTED, marginTop: 6 }}>{td(n)}</div>)}
          </>}
    </QsCard>
  );
}

// ── C12-4 数据质量体检 ─────────────────────────────────────────────────────
type HealthFilter = "all" | "duplicate" | "missing" | "disagree" | "stale";
const TYPE_TONE: Record<string, "ok" | "bad" | "off" | "acc"> = { duplicate: "acc", missing: "off", disagree: "bad", stale: "bad" };
const TYPE_CN: Record<string, string> = { duplicate: "可能重复的客户", missing: "关键字段缺失", disagree: "来源之间长期对不上", stale: "过期数据" };
const DEMO_HEALTH = { ran_at: new Date().toISOString(), ignored: 0, enabled: true, is_boss: true, counts: { duplicate: 1, missing: 1 },
  findings: [
    { id: "d1", type: "duplicate", title: "可能是同一个客户：「Riverside Store」和「Riverside Store Co., Ltd.」", detail: "名字很像，把握中等：是同一家就合并，不是就拆开；系统不会自动合并。", actions: ["merge", "split", "ignore"], examples: [{ entity_id: 1, name: "Riverside Store" }, { entity_id: 2, name: "Riverside Store Co., Ltd." }] },
    { id: "m1", type: "missing", title: "3 个客户没有联系方式", detail: "去业务全景里补上；在来源系统里补好后也会自动同步过来。", actions: ["fill", "ignore"], examples: [{ entity_id: 3, name: "Lim Trading" }] },
  ] };

export function DataHealthPanel({ demo, notify, onOpenEntity }: Props) {
  useLang();
  const [data, setData] = useState<any>(demo ? DEMO_HEALTH : null);
  const [err, setErr] = useState<any>(null);
  const [filter, setFilter] = useState<HealthFilter>("all");
  const [busy, setBusy] = useState(false);
  const load = useCallback(() => {
    if (demo) return;
    setErr(null);
    datahubApi.health().then((r: any) => setData(r && Array.isArray(r.findings) ? r : { findings: [] })).catch((e: any) => setErr(e || {}));
  }, [demo]);
  useEffect(load, [load]);
  const run = async (fn: () => Promise<any>) => {
    if (demo) { notify(t("演示模式不会真的修改")); return; }
    setBusy(true);
    try { const r = await fn(); notify(r?.message ? td(r.message) : t("已保存")); if (r?.ok !== false) load(); }
    catch (e: any) { notify(errText(e)); }
    finally { setBusy(false); }
  };
  const scan = async () => {
    if (demo) { notify(t("演示模式不会真的统计")); return; }
    setBusy(true);
    try { const r = await datahubApi.scanNow(); notify(r?.started ? t("已在后台体检，过几分钟刷新就能看到") : t("正在统计中，请稍后刷新")); }
    catch (e: any) { notify(errText(e)); }
    finally { setBusy(false); }
  };
  const fill = (f: any) => {
    if (f.type === "stale") { notify(t("去「渠道与数据」看一下这个来源的连接状态")); return; }
    const first = (f.examples || [])[0];
    if (onOpenEntity && first?.entity_id != null) onOpenEntity(Number(first.entity_id));
    else notify(t("去业务全景里找到这几条记录补上"));
  };
  if (err) return <QsCard title={t("数据体检")}><Unavailable err={err} what="数据体检" onRetry={load} /></QsCard>;
  if (data === null) return <QsCard title={t("数据体检")}><QsSkelRow i={0} /></QsCard>;
  const items: any[] = (data.findings || []).filter((f: any) => filter === "all" || f.type === filter);
  const when = data.ran_at ? new Date(data.ran_at).toLocaleString() : "";
  return (
    <QsCard title={t("数据体检")} sub={data.ran_at ? tf("上次体检：{x}（每天一次·只提醒不改数据）", { x: when }) : t("还没体检过：每天自动体检一次，也可以点「现在体检」。")}
      action={<SegSlide size="sm" value={filter} onChange={setFilter}
        options={[["all", t("全部")], ["duplicate", t("重复")], ["missing", t("缺信息")], ["disagree", t("对不上")], ["stale", t("过期")]]} />}>
      <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap", marginBottom: 10 }}>
        {(data.enabled || demo) && <QsBtn sm disabled={busy} onClick={() => void scan()}>{t("现在体检")}</QsBtn>}
        {!data.enabled && !demo && <span style={{ fontSize: 12.5, color: WARN }}>{t("数据体检是关着的，不会再体检（老板可在功能开关里打开）；下面是关之前最后一次的结果")}</span>}
        {data.ignored > 0 && <span style={{ fontSize: 12.5, color: MUTED }}>{tf("已忽略 {n} 条", { n: data.ignored })}</span>}
      </div>
      {data.ran_at && items.length === 0 ? <div style={{ fontSize: 13.5, color: MUTED }}>{t("这一栏这次体检没有发现问题")}</div>
        : items.map((f, i) => (
          <QsRow key={f.id} i={i} first={i === 0}
            title={<>{td(f.title)}<span style={{ marginLeft: 8 }}><QsPill tone={TYPE_TONE[f.type] || "off"}>{t(TYPE_CN[f.type] || f.type)}</QsPill></span>
              {f.changed_since_ignore && <span style={{ marginLeft: 6 }}><QsPill tone="bad">{t("忽略后又有变化")}</QsPill></span>}</>}
            desc={<>{td(f.detail)}{(f.examples || []).length > 0 && <div style={{ marginTop: 4 }}>
              {(f.examples || []).slice(0, 5).map((x: any, j: number) => (
                <span key={j} style={{ marginRight: 10, cursor: onOpenEntity ? "pointer" : undefined, textDecoration: onOpenEntity ? "underline" : undefined }}
                  // 可点的例子名键盘也到得了（Tab 聚焦·回车 / 空格打开）
                  {...(onOpenEntity && x.entity_id != null ? { role: "link", tabIndex: 0,
                    onKeyDown: (e: any) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); onOpenEntity(Number(x.entity_id)); } } } : {})}
                  onClick={() => onOpenEntity && x.entity_id != null && onOpenEntity(Number(x.entity_id))}>
                  {td(x.name)}{x.values ? `（${Object.entries(x.values).map(([k, v]) => `${td(k)}${colon()}${td(String(v))}`).join(" / ")}）` : ""}
                </span>))}
            </div>}</>}
            right={<div style={{ display: "flex", gap: 6, flexWrap: "wrap", justifyContent: "flex-end" }}>
              {(f.actions || []).includes("merge") && <QsBtn sm kind="pri" disabled={busy} onClick={async () => {
                if (await uiConfirm(t("确认这两家是同一个客户并合并？合并交给业务全景办，之后两边的记录算一个客户。"))) void run(() => datahubApi.healthPair(f.id, "merge"));
              }}>{t("确认合并")}</QsBtn>}
              {(f.actions || []).includes("split") && <QsBtn sm disabled={busy} onClick={() => void run(() => datahubApi.healthPair(f.id, "split"))}>{t("不是同一个")}</QsBtn>}
              {(f.actions || []).includes("fill") && <QsBtn sm disabled={busy} onClick={() => fill(f)}>{t("去补")}</QsBtn>}
              {(f.actions || []).includes("rule") && data.is_boss && (f.sources || []).map((src: string, j: number) => (
                <QsBtn sm key={src} disabled={busy} onClick={async () => {
                  const lab = td((f.source_labels || [])[j] || src);
                  if (await uiConfirm(tf("以后「{x}」这个字段以 {y} 为准？会写成企业规矩，随时可以在业务全景的企业规矩里改。", { x: td(f.field || ""), y: lab }))) void run(() => datahubApi.healthRule(f.id, src));
                }}>{tf("以 {x} 为准", { x: td((f.source_labels || [])[j] || src) })}</QsBtn>))}
              {(f.actions || []).includes("ignore") && <QsBtn sm disabled={busy} onClick={() => void run(() => datahubApi.healthIgnore(f.id))}>{t("忽略")}</QsBtn>}
            </div>} />
        ))}
    </QsCard>
  );
}

// ── 整块（业务全景里挂这一块即可）─────────────────────────────────────────────
type Section = "fields" | "reports" | "health";
export default function BizDataTools(props: Props) {
  useLang();
  const [sec, setSec] = useState<Section>("health");
  const tabs: Array<[Section, string]> = [["health", t("数据体检")], ["reports", t("跨系统报表")], ["fields", t("字段映射")]];
  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 18 }}>
      <SegSlide value={sec} onChange={setSec} options={tabs} />
      {sec === "health" && <DataHealthPanel {...props} />}
      {sec === "reports" && <BizReportsPanel {...props} />}
      {sec === "fields" && <FieldMappingPanel {...props} />}
    </div>
  );
}
