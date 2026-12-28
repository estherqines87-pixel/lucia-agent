// 「助手与自动化 › 潜在客户」（只老板·出厂默认关·启用前请自行确认当地合规要求）。后端 poc_pharma/prospects_api.py（shared/prospects）。
// 按行业、地区、规模整理潜在客户公司：只用公开信息、只到公司层面，联系人 / 电话 / 邮箱等个人信息一律不收。来源：导入一
// 份公开名录（CSV）或联网查公开信息（按积分）。
import { useCallback, useEffect, useMemo, useState } from "react";
import { bizApi } from "./bizApi";
import { t, td, useLang, tn } from "./i18n";
import { uiConfirm } from "./confirm";
import { LoadFail, loadErrMsg } from "./panelState";
import { QsBtn, QsCard, QsRow, QsSkelRow } from "./SysUI";
import type { PanelProps } from "./BizHub";

type P = { id: number; company: string; industry: string; region: string; size: string; website: string; source: string; notes: string };
const DEMO: P[] = [{ id: 1, company: "Maju Trading Sdn Bhd", industry: "批发", region: "槟城", size: "50", website: "https://maju.my", source: "展会公开名录", notes: "" }];

export default function ProspectsPanel({ demo, notify }: PanelProps) {
  useLang();
  const [d, setD] = useState<any>(null);
  const [ls, setLs] = useState<"loading" | "ok" | "old" | "err">(demo ? "ok" : "loading");
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  const [csv, setCsv] = useState("");
  const [q, setQ] = useState({ industry: "", region: "", size: "" });
  const [group, setGroup] = useState<"industry" | "region" | "size">("industry");
  const load = useCallback(async () => {
    if (demo) { setD({ enabled: true, items: DEMO }); setLs("ok"); return; }
    try { setD(await bizApi.prospects()); setLs("ok"); }
    catch (e: any) { setD(null); setLs(e?.status === 404 ? "old" : e?.status === 403 ? "deny" as any : "err"); setErr(loadErrMsg(e)); }
  }, [demo]);
  useEffect(() => { void load(); }, [load]);
  const act = async (fn: () => Promise<any>, after?: (r: any) => void) => {
    if (demo) { notify(t("演示模式下不会真的执行")); return; }
    if (busy) return;
    setBusy(true);
    try { const r = await fn(); after?.(r); await load(); }
    catch (e: any) { notify(td(String(e?.detail || "")) || t("操作没成功，请稍后再试")); }
    finally { setBusy(false); }
  };
  const items: P[] = d?.items || [];
  const groups = useMemo(() => {
    const m = new Map<string, P[]>();
    for (const x of items) { const k = (x as any)[group] || t("未填"); m.set(k, [...(m.get(k) || []), x]); }
    return [...m.entries()].sort((a, b) => b[1].length - a[1].length);
  }, [items, group]);
  const done = (r: any) => notify(`${t("新增")} ${tn(r?.added ?? 0, "家")}，${t("补全")} ${tn(r?.merged ?? 0, "家")}`);
  return (<>
    <QsCard title={t("潜在客户")} sub={t("只用公开信息、只到公司层面，不收任何个人信息")}>
      {ls === "loading" ? [0, 1].map((i) => <QsSkelRow key={i} i={i} />)
        : ls === "old" ? <div className="qs-note">{t("需要升级服务端后才能使用潜在客户名单")}</div>
        : (ls as string) === "deny" ? <div className="qs-note">{t("只有老板能整理潜在客户名单")}</div>
        : ls === "err" ? <LoadFail msg={err} onRetry={() => { setLs("loading"); void load(); }} color="var(--qs-warn)" />
        : !d?.enabled ? <div className="qs-note">{t("潜在客户名单功能没有打开（合规确认前默认关闭）。确认只收集公开的公司层面信息后，老板可用右上角开关打开。")}</div>
        : <>
          <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap", marginBottom: 8 }}>
            <span style={{ fontSize: 13 }}>{t("按什么分组")}</span>
            <div className="qs-seg">{(["industry", "region", "size"] as const).map((k) => (
              <button key={k} type="button" className={group === k ? "on" : ""} onClick={() => setGroup(k)}>{t(k === "industry" ? "行业" : k === "region" ? "地区" : "规模")}</button>))}</div>
            {items.length > 0 && <QsBtn sm kind="danger" disabled={busy} onClick={async () => { if (await uiConfirm(t("清空整份潜在客户名单？"))) await act(() => bizApi.prospectsClear()); }}>{t("清空")}</QsBtn>}
          </div>
          {!items.length ? <div className="qs-note">{t("名单还是空的：导入一份公开名录，或联网查一查。")}</div>
            : groups.map(([g, rows]) => (
              <section key={g}>
                <div className="qs-sec"><b>{td(g)}</b><span className="qs-sec-r">{tn(rows.length, "家")}</span></div>
                {rows.map((x, i) => (
                  <QsRow key={x.id} i={i} first={i === 0} title={x.company}
                    desc={[td(x.industry), td(x.region), x.size, x.website].filter(Boolean).join(" · ")}
                    why={x.source ? `${t("来源")}：${td(x.source)}` : undefined}
                    right={<QsBtn sm kind="danger" disabled={busy} onClick={() => act(() => bizApi.prospectDelete(x.id))}>{t("删除")}</QsBtn>} />))}
              </section>))}
        </>}
    </QsCard>
    {ls === "ok" && d?.enabled && (
      <QsCard title={t("加进名单")}>
        <div style={{ display: "grid", gap: 10 }}>
          <b style={{ fontSize: 13 }}>{t("联网查公开信息")}</b>
          <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
            <input className="qs-input" style={{ flex: "1 1 120px" }} maxLength={40} placeholder={t("行业")} value={q.industry} onChange={(e) => setQ({ ...q, industry: e.target.value })} />
            <input className="qs-input" style={{ flex: "1 1 120px" }} maxLength={40} placeholder={t("地区")} value={q.region} onChange={(e) => setQ({ ...q, region: e.target.value })} />
            <input className="qs-input" style={{ flex: "1 1 100px" }} maxLength={40} placeholder={t("规模（可不填）")} value={q.size} onChange={(e) => setQ({ ...q, size: e.target.value })} />
            <QsBtn kind="pri" disabled={busy || !(q.industry.trim() || q.region.trim() || q.size.trim())} onClick={() => act(() => bizApi.prospectsSearch(q), done)}>{t("查一查")}</QsBtn>
          </div>
          <b style={{ fontSize: 13 }}>{t("导入公开名录（CSV）")}</b>
          <textarea className="qs-input" style={{ height: 100, padding: 10 }} value={csv} maxLength={1000000}
            placeholder={t("第一行是表头，要有「公司」列；行业、地区、规模、官网、来源、备注可选。联系人、电话、邮箱等列会被自动丢掉。")} onChange={(e) => setCsv(e.target.value)} />
          <div><QsBtn disabled={busy || !csv.trim()} onClick={() => act(() => bizApi.prospectsImport(csv), (r) => { done(r); setCsv(""); })}>{t("导入")}</QsBtn></div>
        </div>
      </QsCard>)}
  </>);
}
