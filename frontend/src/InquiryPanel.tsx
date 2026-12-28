// 「助手与自动化 › 询盘」。后端 poc_pharma/inquiry_api.py（shared/inquiry_router）。客户在网页客服 / 海外渠道留了联系方
// 式 → 自动按意向打分（A/B/C·每一分都写原因）→ 按老板配的规则派给销售 → 到点没跟进提醒一次再报老板。员工只看派给自己的；
// 老板 / 经理看全部、可改派；分配规则只老板改。
import { useCallback, useEffect, useState } from "react";
import { api } from "./api";
import { bizApi } from "./bizApi";
import { uiConfirm } from "./confirm";
import { t, td, useLang } from "./i18n";
import { LoadFail, loadErrMsg } from "./panelState";
import { QsBtn, QsCard, QsPill, QsRow, QsSkelRow } from "./SysUI";
import type { PanelProps } from "./BizHub";

type Inq = { id: number; status: string; grade: string; score: number; reasons: string[]; text: string; name: string; company: string;
  region: string; source: string; contact: string; assignee_uid: number | null; assignee: string; created_at: string; mine: boolean; pruned?: boolean };
type Member = { user_id: number; name: string; role: string };
type Rule = { keywords: string[]; regions: string[]; sources: string[]; min_grade: string; assignee_uid: number };
const ST_CN: Record<string, string> = { new: "未分配", assigned: "待跟进", contacted: "已联系", won: "已成交", closed: "已关闭", invalid: "无效" };
const GRADE_TONE: Record<string, "ok" | "acc" | "off"> = { A: "ok", B: "acc", C: "off" };
const DEMO: Inq[] = [{ id: 1, status: "assigned", grade: "A", score: 85, reasons: ["要批量 / 长期合作 +20", "问价格 / 要报价 +15"], text: "连锁门店想长期采购，尽快报价",
  name: "", company: "Maple Retail", region: "", source: "web", contact: "138****78", assignee_uid: 5, assignee: "Olivia Hayes", created_at: new Date().toISOString(), mine: false }];

/** 「要批量 / 长期合作 +20」→ 原因按词典翻、分数原样。 */
function reasonText(r: string): string {
  const m = /^(.*?)\s*([+-]?\d+)$/.exec(String(r || ""));
  return m ? `${td(m[1])} ${m[2]}` : td(r);
}

export default function InquiryPanel({ demo, notify, role }: PanelProps) {
  useLang();
  const [d, setD] = useState<any>(null);
  const [ls, setLs] = useState<"loading" | "ok" | "old" | "err">(demo ? "ok" : "loading");
  const [err, setErr] = useState("");
  const [only, setOnly] = useState(true);
  const [open, setOpen] = useState<number | null>(null);
  const [cfg, setCfg] = useState<any>(null);
  // 分配规则（config）读失败原来静默吞掉 → 规则卡整块消失像「没有规则」；现在分三态（404＝需要升级服务端 / 其它＝LoadFail）
  const [cfgSt, setCfgSt] = useState<"ok" | "old" | "err">("ok");
  const [cfgErr, setCfgErr] = useState("");
  const [team, setTeam] = useState<Member[] | null>(null);   // 经理的改派名单（config 只给老板）
  const [add, setAdd] = useState({ text: "", contact: "", company: "", region: "" });
  const [busy, setBusy] = useState(false);
  const boss = role === "boss";

  const load = useCallback(async () => {
    if (demo) { setD({ enabled: true, items: DEMO, can_assign: true, is_boss: true, members: [{ user_id: 5, name: "Olivia Hayes", role: "sales" }] }); setLs("ok"); return; }
    try {
      const list: any = await bizApi.inquiries();
      setD(list);
      if (boss) {
        try { setCfg(await bizApi.inquiryConfig()); setCfgSt("ok"); }
        catch (e: any) { setCfg(null); setCfgSt(e?.status === 404 ? "old" : "err"); setCfgErr(loadErrMsg(e)); }
      } else if (list?.can_assign && !Array.isArray(list?.members)) {
        // 经理：列表接口没带 members（旧后端）、config 又只给老板 → 用「我的团队」里能看到的人当改派名单（只读接口·只到团队成员）
        try { const tm: any = await api.teamOverview(1); setTeam(((tm?.members || []) as any[]).map((m) => ({ user_id: Number(m.user_id), name: String(m.name || ""), role: "" })).filter((m) => m.user_id)); }
        catch { setTeam([]); }
      }
      setLs("ok");
    } catch (e: any) { setD(null); setLs(e?.status === 404 ? "old" : "err"); setErr(loadErrMsg(e)); }
  }, [demo, boss]);
  useEffect(() => { void load(); }, [load]);
  const act = async (fn: () => Promise<any>, ok?: string) => {
    if (demo) { notify(t("演示模式下不会真的执行")); return; }
    if (busy) return;
    setBusy(true);
    // 后端给了一句提醒（如改派成功、但这条询盘对上的是老客户，被派的人暂时看不到金额）就显示那一句
    try { const r: any = await fn(); if (r?.note) notify(td(String(r.note))); else if (ok) notify(t(ok)); await load(); }
    catch (e: any) { notify(td(String(e?.detail || "")) || t("操作没成功，请稍后再试")); }
    finally { setBusy(false); }
  };
  // 改派名单：列表接口带的 members（服务端给老板 / 经理）> 老板的 config.members > 经理的团队成员
  const members: Member[] = Array.isArray(d?.members) ? d.members : (cfg?.members || team || []);
  const items: Inq[] = (d?.items || []).filter((x: Inq) => !only || x.status === "new" || x.status === "assigned");

  return (<>
    <QsCard title={t("询盘")} sub={t("按意向自动打分、派给对应销售，到点没跟进会提醒")}>
      {ls === "loading" ? [0, 1].map((i) => <QsSkelRow key={i} i={i} />)
        : ls === "old" ? <div className="qs-note">{t("需要升级服务端后才能使用询盘自动分配")}</div>
        : ls === "err" ? <LoadFail msg={err} onRetry={() => { setLs("loading"); void load(); }} color="var(--qs-warn)" />
        : !d?.enabled ? <div className="qs-note">{t("询盘自动分配功能已关闭（老板可在「助手与自动化」页打开）")}</div>
        : <>
          <div className="qs-seg" style={{ marginBottom: 8 }}>
            <button type="button" className={only ? "on" : ""} onClick={() => setOnly(true)}>{t("待跟进")}</button>
            <button type="button" className={!only ? "on" : ""} onClick={() => setOnly(false)}>{t("全部")}</button>
          </div>
          {!items.length ? <div className="qs-note">{only ? t("没有待跟进的询盘。") : t("还没有询盘。")}</div>
            : items.map((x, i) => (
              <QsRow key={x.id} i={i} first={i === 0} title={x.pruned ? t("（客户原话已过保留期，已清掉）") : (td(x.text).slice(0, 60) || t("（没写需求）"))} go onClick={() => setOpen(open === x.id ? null : x.id)}
                tag={<>{" "}<QsPill tone={GRADE_TONE[x.grade] || "off"}>{x.grade} · {x.score}</QsPill>{" "}<QsPill tone="off">{t(ST_CN[x.status] || x.status)}</QsPill></>}
                desc={[x.company, x.contact, x.assignee ? `${t("跟进人")}：${x.assignee}` : t("未分配")].filter(Boolean).join(" · ")}>
                {open === x.id && (
                  <div style={{ display: "grid", gap: 8, marginTop: 6 }} onClick={(e) => e.stopPropagation()}>
                    <div style={{ fontSize: 13, color: "var(--qs-ink2)" }}>{t("打分依据")}：{x.reasons.map(reasonText).join("；")}</div>
                    <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                      {(["contacted", "won", "closed", "invalid"] as const).map((s) => (
                        <QsBtn key={s} sm disabled={busy || x.status === s} onClick={() => act(() => bizApi.inquiryStatus(x.id, s), "已更新")}>{t(ST_CN[s])}</QsBtn>))}
                      {d?.can_assign && !members.length && (
                        <span className="qs-note" style={{ padding: 0 }}>{t("暂时没有可改派的人：经理只能改派给自己团队里的人（要先设好组织架构），或请老板改派。")}</span>)}
                      {d?.can_assign && members.length > 0 && (
                        <select className="qs-input" value={x.assignee_uid ?? ""} aria-label={t("改派给")}
                          onChange={(e) => { const v = Number(e.target.value); if (v) void act(() => bizApi.inquiryAssign(x.id, v), "已改派"); }}>
                          <option value="">{t("改派给…")}</option>
                          {members.map((m) => <option key={m.user_id} value={m.user_id}>{m.name}</option>)}
                        </select>)}
                      {boss && <QsBtn sm kind="danger" disabled={busy} onClick={async () => { if (await uiConfirm(t("删除这条询盘？客户原话和联系方式会一起删掉，删了找不回来。"))) await act(() => bizApi.inquiryDelete(x.id), "已删除"); }}>{t("删除")}</QsBtn>}
                    </div>
                  </div>)}
              </QsRow>))}
        </>}
    </QsCard>
    {ls === "ok" && d?.enabled && (
      <QsCard title={t("手动录一条询盘")}>
        <div style={{ display: "grid", gap: 8 }}>
          <input className="qs-input" placeholder={t("客户要什么（必填）")} maxLength={2000} value={add.text} onChange={(e) => setAdd({ ...add, text: e.target.value })} />
          <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
            <input className="qs-input" style={{ flex: "1 1 140px" }} placeholder={t("联系方式")} maxLength={120} value={add.contact} onChange={(e) => setAdd({ ...add, contact: e.target.value })} />
            <input className="qs-input" style={{ flex: "1 1 140px" }} placeholder={t("公司")} maxLength={120} value={add.company} onChange={(e) => setAdd({ ...add, company: e.target.value })} />
            <input className="qs-input" style={{ flex: "1 1 100px" }} placeholder={t("地区")} maxLength={60} value={add.region} onChange={(e) => setAdd({ ...add, region: e.target.value })} />
          </div>
          <div><QsBtn kind="pri" disabled={busy || !add.text.trim()} onClick={() => act(async () => { await bizApi.inquiryAdd(add); setAdd({ text: "", contact: "", company: "", region: "" }); }, "已录入")}>{t("录入")}</QsBtn></div>
        </div>
      </QsCard>)}
    {ls === "ok" && boss && cfg && <RulesCard cfg={cfg} demo={demo} notify={notify} onSaved={load} />}
    {ls === "ok" && boss && !demo && cfgSt !== "ok" && (
      <QsCard title={t("分配规则")}>
        {cfgSt === "old" ? <div className="qs-note">{t("需要升级服务端后才能设置询盘分配规则")}</div>
          : <LoadFail msg={cfgErr} onRetry={() => { void load(); }} color="var(--qs-warn)" />}
      </QsCard>)}
  </>);
}

function RulesCard({ cfg, demo, notify, onSaved }: { cfg: any; demo?: boolean; notify: (m: string) => void; onSaved: () => void }) {
  useLang();
  const c = cfg.config || {};
  const members: Member[] = cfg.members || [];
  const [rules, setRules] = useState<Rule[]>(c.rules || []);
  const [pool, setPool] = useState<number[]>(c.pool || []);
  const [ga, setGa] = useState<number>(c.grade_a ?? 70);
  const [gb, setGb] = useState<number>(c.grade_b ?? 40);
  const [rh, setRh] = useState<Record<string, number>>(c.remind_hours || { A: 2, B: 24, C: 72 });
  const [busy, setBusy] = useState(false);
  const list = (s: string) => s.split(/[,，、\s]+/).map((x) => x.trim()).filter(Boolean);
  const save = async () => {
    if (demo) { notify(t("演示模式下不会真的执行")); return; }
    setBusy(true);
    try { await bizApi.inquiryConfigSave({ rules, pool, grade_a: ga, grade_b: gb, remind_hours: rh }); notify(t("已保存")); onSaved(); }
    catch (e: any) { notify(td(String(e?.detail || "")) || t("保存失败")); }
    finally { setBusy(false); }
  };
  return (
    <QsCard title={t("分配规则")} sub={t("从上到下第一条对上的规则派人；都没对上就在轮流名单里轮着派")}>
      <div style={{ display: "grid", gap: 10 }}>
        {rules.map((r, i) => (
          <div key={i} style={{ display: "flex", gap: 6, flexWrap: "wrap", alignItems: "center" }}>
            <input className="qs-input" style={{ flex: "1 1 140px" }} placeholder={t("关键词（逗号分隔）")} defaultValue={r.keywords.join("，")}
              onBlur={(e) => setRules(rules.map((x, j) => j === i ? { ...x, keywords: list(e.target.value) } : x))} />
            <input className="qs-input" style={{ flex: "1 1 110px" }} placeholder={t("地区（逗号分隔）")} defaultValue={r.regions.join("，")}
              onBlur={(e) => setRules(rules.map((x, j) => j === i ? { ...x, regions: list(e.target.value) } : x))} />
            <select className="qs-input" value={r.min_grade} aria-label={t("最低档位")} onChange={(e) => setRules(rules.map((x, j) => j === i ? { ...x, min_grade: e.target.value } : x))}>
              {["A", "B", "C"].map((g) => <option key={g} value={g}>{t("至少")} {g}</option>)}
            </select>
            <select className="qs-input" value={r.assignee_uid} aria-label={t("派给")} onChange={(e) => setRules(rules.map((x, j) => j === i ? { ...x, assignee_uid: Number(e.target.value) } : x))}>
              {members.map((m) => <option key={m.user_id} value={m.user_id}>{m.name}</option>)}
            </select>
            <QsBtn sm kind="danger" onClick={() => setRules(rules.filter((_x, j) => j !== i))}>{t("删除")}</QsBtn>
          </div>))}
        <div><QsBtn sm disabled={!members.length} onClick={() => setRules([...rules, { keywords: [], regions: [], sources: [], min_grade: "C", assignee_uid: members[0]?.user_id || 0 }])}>{t("加一条规则")}</QsBtn></div>
        <div style={{ display: "grid", gap: 6 }}><b style={{ fontSize: 13 }}>{t("轮流名单")}</b>
          <div style={{ display: "flex", gap: 10, flexWrap: "wrap" }}>
            {members.map((m) => (
              <label key={m.user_id} style={{ display: "inline-flex", gap: 4, alignItems: "center", fontSize: 13 }}>
                <input type="checkbox" checked={pool.includes(m.user_id)} onChange={() => setPool(pool.includes(m.user_id) ? pool.filter((u) => u !== m.user_id) : [...pool, m.user_id])} />{m.name}
              </label>))}
          </div>
        </div>
        <div style={{ display: "flex", gap: 10, flexWrap: "wrap", alignItems: "center", fontSize: 13 }}>
          <span>{t("A 档至少")}</span><input className="qs-input" style={{ width: 70 }} type="number" min={1} max={100} value={ga} onChange={(e) => setGa(Number(e.target.value))} />
          <span>{t("B 档至少")}</span><input className="qs-input" style={{ width: 70 }} type="number" min={0} max={99} value={gb} onChange={(e) => setGb(Number(e.target.value))} />
        </div>
        <div style={{ display: "flex", gap: 10, flexWrap: "wrap", alignItems: "center", fontSize: 13 }}>
          <span>{t("多少小时没跟进就提醒")}</span>
          {["A", "B", "C"].map((g) => (
            <label key={g} style={{ display: "inline-flex", gap: 4, alignItems: "center" }}>{g}
              <input className="qs-input" style={{ width: 70 }} type="number" min={1} max={720} value={rh[g] ?? 24} onChange={(e) => setRh({ ...rh, [g]: Number(e.target.value) })} />
            </label>))}
        </div>
        <div><QsBtn kind="pri" disabled={busy} onClick={save}>{t("保存")}</QsBtn></div>
      </div>
    </QsCard>
  );
}
