// 「助手与自动化 › 自动触发」（只老板和经理）。后端 poc_pharma/triggers_api.py（shared/auto_triggers）。条件（客户多少
// 天没下单 / 库存低于安全线 / 客户多少天没联系）到了 → 通知我，或以我的身份交给同事处理。交给同事时权限、风控、审批、价
// 格红线全部照旧；要确认的操作同事只会说明、不会执行。
import { useCallback, useEffect, useState } from "react";
import { bizApi } from "./bizApi";
import { t, td, useLang } from "./i18n";
import { uiConfirm } from "./confirm";
import { LoadFail, loadErrMsg } from "./panelState";
import { QsBtn, QsCard, QsPill, QsRow, QsSkelRow } from "./SysUI";
import type { PanelProps } from "./BizHub";

type Rule = { id: number; status: string; name: string; condition: string; days?: number; threshold?: number; category?: string;
  vip_only?: boolean; action: string; agent?: string; instruction?: string; last_run_at?: string; last_hits?: string[]; last_result?: string };
const COND: Record<string, string> = { customer_no_order_days: "客户多少天没下单", inventory_below: "库存低于安全线", customer_no_contact_days: "客户多少天没联系" };
const ACT: Record<string, string> = { notify: "通知我", ask_agent: "交给同事处理" };
const AGENTS: Record<string, string> = { client: "Iris", cockpit: "Atlas", sales: "Aria" };
const EMPTY = { name: "", condition: "customer_no_order_days", days: 30, threshold: 50, category: "", vip_only: false,
  action: "notify", agent: "client", instruction: "" };
const DEMO: Rule[] = [{ id: 1, status: "active", name: "老客户回访", condition: "customer_no_order_days", days: 30, action: "ask_agent",
  agent: "client", instruction: "给每位客户写一封问候跟进邮件草稿", last_hits: ["Maple Retail（40 天没下单）"], last_result: "已通知（1 条）" }];

export default function TriggersPanel({ demo, notify }: PanelProps) {
  useLang();
  const [d, setD] = useState<any>(null);
  const [ls, setLs] = useState<"loading" | "ok" | "old" | "err">(demo ? "ok" : "loading");
  const [err, setErr] = useState("");
  const [edit, setEdit] = useState<(typeof EMPTY & { id?: number }) | null>(null);
  const [busy, setBusy] = useState(false);
  const load = useCallback(async () => {
    if (demo) { setD({ enabled: true, items: DEMO }); setLs("ok"); return; }
    try { setD(await bizApi.triggers()); setLs("ok"); }
    catch (e: any) { setD(null); setLs(e?.status === 404 ? "old" : "err"); setErr(loadErrMsg(e)); }
  }, [demo]);
  useEffect(() => { void load(); }, [load]);
  const act = async (fn: () => Promise<any>, ok?: string, after?: (r: any) => void) => {
    if (demo) { notify(t("演示模式下不会真的执行")); return; }
    if (busy) return;
    setBusy(true);
    try { const r = await fn(); if (ok) notify(t(ok)); after?.(r); await load(); }
    catch (e: any) { notify(td(String(e?.detail || "")) || t("操作没成功，请稍后再试")); }
    finally { setBusy(false); }
  };
  const items: Rule[] = d?.items || [];
  const condLine = (r: Rule) => r.condition === "inventory_below"
    ? `${t("库存低于")} ${r.threshold}${r.category ? ` · ${r.category}` : ""}`
    : `${t(COND[r.condition] || r.condition)}：${r.days}${r.vip_only ? ` · ${t("只看 VIP")}` : ""}`;
  return (<>
    <QsCard title={t("自动触发")} sub={t("条件到了自动提醒，或交给同事处理；权限、审批、价格红线照旧")}
      action={d?.enabled && !edit ? <QsBtn kind="pri" sm onClick={() => setEdit({ ...EMPTY })}>{t("新建规则")}</QsBtn> : undefined}>
      {ls === "loading" ? [0, 1].map((i) => <QsSkelRow key={i} i={i} />)
        : ls === "old" ? <div className="qs-note">{t("需要升级服务端后才能使用自动触发")}</div>
        : ls === "err" ? <LoadFail msg={err} onRetry={() => { setLs("loading"); void load(); }} color="var(--qs-warn)" />
        : !d?.enabled ? <div className="qs-note">{t("条件触发功能已关闭（老板可在「助手与自动化」页打开）")}</div>
        : !items.length ? <div className="qs-note">{t("还没有触发规则。")}</div>
        : items.map((r, i) => (
          <QsRow key={r.id} i={i} first={i === 0} title={r.name}
            tag={<>{" "}<QsPill tone={r.status === "active" ? "ok" : "off"}>{r.status === "active" ? t("运行中") : t("已暂停")}</QsPill></>}
            desc={`${condLine(r)} → ${t(ACT[r.action] || r.action)}${r.action === "ask_agent" ? `（${AGENTS[r.agent || ""] || ""}）` : ""}`}
            why={r.last_result ? `${t("上次")}：${td(r.last_result)}${r.last_hits?.length ? ` · ${r.last_hits.slice(0, 3).map((h) => td(h)).join("、")}` : ""}` : undefined}
            right={<span style={{ display: "inline-flex", gap: 6, flexWrap: "wrap" }}>
              <QsBtn sm disabled={busy} onClick={() => act(() => bizApi.triggerRun(r.id), "", (x) => notify(td(String(x?.result || ""))))}>{t("现在跑一次")}</QsBtn>
              <QsBtn sm onClick={() => setEdit({ ...EMPTY, ...r, days: r.days ?? 30, threshold: r.threshold ?? 50, category: r.category || "",
                vip_only: !!r.vip_only, agent: r.agent || "client", instruction: r.instruction || "" })}>{t("编辑")}</QsBtn>
              <QsBtn sm disabled={busy} onClick={() => act(() => bizApi.triggerStatus(r.id, r.status === "active" ? "paused" : "active"))}>{r.status === "active" ? t("暂停") : t("启用")}</QsBtn>
              <QsBtn sm kind="danger" disabled={busy} onClick={async () => { if (await uiConfirm(t("删除这条触发规则？"))) await act(() => bizApi.triggerDelete(r.id)); }}>{t("删除")}</QsBtn>
            </span>} />))}
    </QsCard>
    {edit && (
      <QsCard title={edit.id ? t("编辑触发规则") : t("新建触发规则")}>
        <div style={{ display: "grid", gap: 10 }}>
          <input className="qs-input" maxLength={30} placeholder={t("规则名字，例如：老客户回访")} value={edit.name} onChange={(e) => setEdit({ ...edit, name: e.target.value })} />
          <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center", fontSize: 13 }}>
            <select className="qs-input" value={edit.condition} aria-label={t("条件")} onChange={(e) => setEdit({ ...edit, condition: e.target.value })}>
              {Object.entries(COND).map(([k, v]) => <option key={k} value={k}>{t(v)}</option>)}
            </select>
            {edit.condition === "inventory_below" ? <>
              <span>{t("库存低于")}</span>
              <input className="qs-input" style={{ width: 90 }} type="number" min={0} value={edit.threshold} onChange={(e) => setEdit({ ...edit, threshold: Number(e.target.value) })} />
              <input className="qs-input" style={{ width: 140 }} placeholder={t("只看某个品类（可不填）")} value={edit.category} onChange={(e) => setEdit({ ...edit, category: e.target.value })} />
            </> : <>
              <input className="qs-input" style={{ width: 80 }} type="number" min={1} max={365} value={edit.days} onChange={(e) => setEdit({ ...edit, days: Number(e.target.value) })} />
              <span>{t("天")}</span>
              <label style={{ display: "inline-flex", gap: 4, alignItems: "center" }}><input type="checkbox" checked={edit.vip_only} onChange={() => setEdit({ ...edit, vip_only: !edit.vip_only })} />{t("只看 VIP")}</label>
            </>}
          </div>
          <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center", fontSize: 13 }}>
            <select className="qs-input" value={edit.action} aria-label={t("动作")} onChange={(e) => setEdit({ ...edit, action: e.target.value })}>
              {Object.entries(ACT).map(([k, v]) => <option key={k} value={k}>{t(v)}</option>)}
            </select>
            {edit.action === "ask_agent" && (
              <select className="qs-input" value={edit.agent} aria-label={t("交给谁")} onChange={(e) => setEdit({ ...edit, agent: e.target.value })}>
                {Object.entries(AGENTS).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
              </select>)}
          </div>
          {edit.action === "ask_agent" && (
            <textarea className="qs-input" style={{ height: 70, padding: 10 }} maxLength={500} value={edit.instruction}
              placeholder={t("要同事做什么，例如：给每位客户写一封问候跟进邮件草稿")} onChange={(e) => setEdit({ ...edit, instruction: e.target.value })} />)}
          <div className="qs-note">{t("同一个客户或产品 7 天内只处理一次；交给同事时按你的权限办，要审批的照样等审批。")}</div>
          <div style={{ display: "flex", gap: 8 }}>
            <QsBtn kind="pri" disabled={busy || !edit.name.trim()} onClick={() => act(() => (edit.id ? bizApi.triggerUpdate(edit.id, edit) : bizApi.triggerCreate(edit)),
              "已保存", () => setEdit(null))}>{t("保存")}</QsBtn>
            <QsBtn onClick={() => setEdit(null)}>{t("取消")}</QsBtn>
          </div>
        </div>
      </QsCard>)}
  </>);
}
