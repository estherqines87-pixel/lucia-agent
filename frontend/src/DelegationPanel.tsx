// 代批（组织架构·第 6.5 节）把自己的审批交给别人一段时间：默认 30 天、最长 90 天，建好后可延长 / 缩短 / 提前收回；代批
// 人只能批代批额度以内的（还不超过委托人自己此刻的额度），超了照常往上送；没有数字的单（特批 / 返点类）默认不能代批，建
// 的时候单独勾。老板给任何有审批职责的人建；老板打开「上级可自己指定代批人」后上级只能给自己建。后端
// /api/dashboard/delegations*（poc_pharma/grant_api.py）：写操作要再验身 → api 层 withReauth；旧后端 404 → 提示升级。只
// 被 2.0 外壳引用（「员工与权限」「审批中心 → 代批」「组织管理」）；两壳拷贝不碰。读不到如实说 + 重试；文字链接改成按钮、
// 输入框带名字；409 / 404 重新加载。
import { useEffect, useState } from "react";
import { api } from "./api";
import { uiConfirm } from "./confirm";
import { t, td, tf, useLang } from "./i18n";
import { moneySym, stripMoney, unitLabel } from "./money";   // E4-2 企业本币：代批额度的符号跟本币（人民币 = 改前「¥」）
import { LoadFail, loadErrMsg } from "./panelState";

const ITEMS: Array<[string, string, string]> = [
  ["deal_amount", "单笔成交金额", "¥"], ["discount_pct", "让价幅度", "%"], ["price_change_pct", "改正常价幅度", "%"], ["gift_spend", "客情单笔", "¥"],
];
const STATUS: Record<string, string> = { active: "生效中", scheduled: "还没开始", expired: "已到期", revoked: "已收回", paused: "暂停（账号不可用）" };
const REASON: Record<string, string> = { manual: "手动收回", expired: "到期", left: "离开", moved: "调岗", disabled: "账号停用", deleted: "账号已删除", bulk: "一键收回" };

const day = (iso: string) => String(iso || "").slice(0, 10);
const localInput = (d: Date) => new Date(d.getTime() - d.getTimezoneOffset() * 60000).toISOString().slice(0, 16);

export default function DelegationPanel({ T, demo, Section, ping, bare }: {
  T?: any; demo?: boolean; Section?: any; ping: (m: string) => void; bare?: boolean;
}) {
  useLang();
  const [data, setData] = useState<any>(null);
  const [outdated, setOutdated] = useState(false);
  const [form, setForm] = useState<any>(null);
  const [ext, setExt] = useState<Record<number, string>>({});
  const [busy, setBusy] = useState(false);
  const [fail, setFail] = useState<string | null>(null);
  const ink3 = T?.ink3 || "var(--qs-ink3, #6b6780)";
  const line = T?.rowLine || "1px solid rgba(0,0,0,.06)";
  const muted = { fontSize: 12.5, color: ink3 } as const;
  const input = { height: 28, borderRadius: 8, border: "1px solid rgba(0,0,0,.14)", padding: "0 8px", fontSize: 12.5,
    background: "transparent", color: T?.body || "inherit" } as const;
  const load = () => {
    if (demo) { setData({ items: [], can_create: true, self_only: false, delegators: [], people: [], default_days: 30, max_days: 90 }); return; }
    setFail(null);
    api.delegations().then((r: any) => { setData(r); setOutdated(false); })
      .catch((e: any) => { if (e?.status === 404) setOutdated(true); else setFail(loadErrMsg(e)); setData(null); });
  };
  useEffect(load, [demo]);

  const run = async (fn: () => Promise<any>, ok: string) => {
    if (busy) return;
    setBusy(true);
    try { await fn(); ping(t(ok)); load(); }
    catch (e: any) {
      if (!e?.cancelled) {
        ping(td(String(e?.detail || "")) || t("操作失败，请重试"));
        if (e?.status === 409 || e?.status === 404) load();
      }
    }
    finally { setBusy(false); }
  };
  const startForm = () => {
    const now = new Date();
    const end = new Date(now.getTime() + (data?.default_days || 30) * 86400e3);
    setForm({ delegator: data?.self_only ? String(data?.delegators?.[0]?.user_id || "") : "", delegate: "",
      starts: localInput(now), ends: localInput(end), caps: {}, unmeasured: false });
  };
  const submit = () => {
    if (!form?.delegator || !form?.delegate) { ping(t("请选委托人和代批人")); return; }
    const caps: Record<string, number> = {};
    for (const [k] of ITEMS) {
      const v = stripMoney(form.caps?.[k] ?? "").replace(/%/g, "");
      if (v !== "") { const n = Number(v); if (!Number.isFinite(n) || n < 0) { ping(t("代批额度填得不对")); return; } caps[k] = n; }
    }
    void run(() => api.delegationCreate({ delegator_uid: Number(form.delegator), delegate_uid: Number(form.delegate),
      starts_at: new Date(form.starts).toISOString(), ends_at: new Date(form.ends).toISOString(), caps,
      allow_unmeasured: !!form.unmeasured }).then((r) => { setForm(null); return r; }), "代批已设好");
  };
  const revoke = async (it: any) => {
    if (!(await uiConfirm(tf("收回代批 {x}？收回后代批人马上不能再替他批。", { x: it.code })))) return;
    void run(() => api.delegationRevoke(Number(it.id)), "已收回");
  };
  const extend = (it: any) => {
    const v = ext[it.id];
    if (!v) { ping(t("先选新的结束时间")); return; }
    void run(() => api.delegationExtend(Number(it.id), new Date(v).toISOString()).then((r) => {
      setExt((x) => { const n = { ...x }; delete n[it.id]; return n; }); return r; }), "结束时间已改");
  };

  const items: any[] = data?.items || [];
  const btn = (label: string, fn: () => void, color: string, bold?: boolean) => (
    <button type="button" className="qk-link" onClick={fn} disabled={busy}
      style={{ fontSize: 13, color, cursor: busy ? "default" : "pointer", fontWeight: bold ? 600 : 400, background: "none", border: "none",
        padding: 0, fontFamily: "inherit" }}>{t(label)}</button>
  );
  const body = outdated ? <div style={{ fontSize: 13.5, color: "#b45309", padding: "8px 4px" }}>{t("需要升级服务端后才能设置代批")}</div>
    : fail !== null ? <LoadFail msg={fail} onRetry={load} />
    : !data ? <div style={{ ...muted, padding: "8px 4px" }}>{t("正在载入…")}</div> : (<>
      <div style={{ ...muted, padding: "0 4px 8px" }}>
        {t("把自己的审批交给别人一段时间（默认 30 天，最长 90 天，建好后可以改时间或提前收回）。代批人只能批代批额度以内的，而且不超过委托人自己此刻的额度；超了照常往上送。没有数字的单（特批、返点这类）默认不能代批，要建的时候单独勾。")}
      </div>
      {data.can_create && !form && (
        <div style={{ padding: "0 4px 8px" }}>
          {btn("新建代批", startForm, T?.acc || "#6d28d9")}
          {data.self_only && <span style={{ ...muted, marginLeft: 8 }}>{t("（上级只能给自己指定代批人）")}</span>}
        </div>
      )}
      {form && (
        <div style={{ border: line, borderRadius: 12, padding: "10px 12px", margin: "0 4px 10px", display: "grid", gap: 8 }}>
          <div style={{ display: "flex", gap: 10, flexWrap: "wrap", alignItems: "center", fontSize: 13 }}>
            <span>{t("委托人")}</span>
            <select value={form.delegator} disabled={data.self_only} aria-label={t("委托人")} onChange={(e) => setForm({ ...form, delegator: e.target.value })} style={{ ...input, maxWidth: "100%" }}>
              <option value="">{t("选一位")}</option>
              {(data.delegators || []).map((p: any) => <option key={p.user_id} value={String(p.user_id)}>{td(p.name)}</option>)}
            </select>
            <span>{t("交给")}</span>
            <select value={form.delegate} aria-label={t("代批人")} onChange={(e) => setForm({ ...form, delegate: e.target.value })} style={{ ...input, maxWidth: "100%" }}>
              <option value="">{t("选一位")}</option>
              {(data.people || []).filter((p: any) => String(p.user_id) !== String(form.delegator))
                .map((p: any) => <option key={p.user_id} value={String(p.user_id)}>{td(p.name)}</option>)}
            </select>
          </div>
          <div style={{ display: "flex", gap: 10, flexWrap: "wrap", alignItems: "center", fontSize: 13 }}>
            <span>{t("从")}</span><input type="datetime-local" value={form.starts} aria-label={t("开始时间")} onChange={(e) => setForm({ ...form, starts: e.target.value })} style={{ ...input, maxWidth: "100%" }} />
            <span>{t("到")}</span><input type="datetime-local" value={form.ends} aria-label={t("结束时间")} onChange={(e) => setForm({ ...form, ends: e.target.value })} style={{ ...input, maxWidth: "100%" }} />
          </div>
          <div style={{ display: "flex", gap: 12, flexWrap: "wrap", fontSize: 12.5 }}>
            {ITEMS.map(([k, label, unit]) => (
              <label key={k} style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
                <span>{t(label)}</span>
                <input value={form.caps?.[k] ?? ""} placeholder={t("不能代批")} inputMode="decimal" aria-label={t(label)}
                  onChange={(e) => setForm({ ...form, caps: { ...form.caps, [k]: e.target.value } })} style={{ ...input, width: 96 }} />
                <span style={muted}>{unitLabel(unit)}</span>
              </label>
            ))}
          </div>
          <label style={{ fontSize: 12.5, display: "inline-flex", gap: 6, alignItems: "center" }}>
            <input type="checkbox" checked={!!form.unmeasured} onChange={(e) => setForm({ ...form, unmeasured: e.target.checked })} />
            {t("也能代批没有数字的单（特批、返点这类·默认不能·老板那一层的这类单仍由老板本人批）")}
          </label>
          <div style={{ display: "flex", gap: 12 }}>
            {btn("保存", submit, T?.acc || "#6d28d9", true)}
            {btn("取消", () => setForm(null), ink3)}
          </div>
        </div>
      )}
      {!items.length ? <div style={{ ...muted, padding: "6px 4px" }}>{t("还没有代批")}</div> : items.map((it: any) => (
        <div key={it.id} data-delegation={it.id} style={{ padding: "8px 4px", borderBottom: line, fontSize: 13 }}>
          <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap" }}>
            <span style={{ fontWeight: 600 }}>{tf("{x} 交给 {y}", { x: td(it.delegator), y: td(it.delegate) })}</span>
            <span style={muted}>{it.code}</span>
            <span style={{ ...muted, color: it.status === "active" ? "#15803d" : ink3 }}>{t(STATUS[it.status] || it.status)}</span>
            {it.revoke_reason && it.status !== "active" && <span style={muted}>{t(REASON[it.revoke_reason] || it.revoke_reason)}</span>}
          </div>
          <div style={{ ...muted, marginTop: 2 }}>
            {day(it.starts_at)} → {day(it.ends_at)}
            {" · "}{Object.keys(it.caps || {}).length
              ? ITEMS.filter(([k]) => it.caps?.[k] != null).map(([k, label, unit]) => `${t(label)} ${unit === "¥" ? moneySym() : ""}${Number(it.caps[k]).toLocaleString()}${unit === "%" ? "%" : ""}`).join(" / ")
              : t("没设代批额度（只能处理没有数字的单）")}
            {it.allow_unmeasured ? ` · ${t("含没有数字的单")}` : ""}
          </div>
          {it.can_manage && (
            <div style={{ display: "flex", gap: 10, alignItems: "center", marginTop: 6, flexWrap: "wrap" }}>
              <input type="datetime-local" value={ext[it.id] || ""} max={localInput(new Date(it.max_ends_at))}
                onChange={(e) => setExt({ ...ext, [it.id]: e.target.value })} style={{ ...input, maxWidth: "100%" }} aria-label={t("新的结束时间")} />
              {btn("改结束时间", () => extend(it), T?.acc || "#6d28d9")}
              {btn("提前收回", () => void revoke(it), "#c2410c")}
              <span style={muted}>{tf("最晚可到 {x}", { x: day(it.max_ends_at) })}</span>
            </div>
          )}
        </div>
      ))}
    </>);
  if (bare || !Section) return <div className="qs-in">{body}</div>;
  return <Section title={t("代批")} extra={<span style={{ fontSize: 12.5, color: ink3 }}>{t("到期自动收回")}</span>}>{body}</Section>;
}
