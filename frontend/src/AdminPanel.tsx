// 管理员与一键收回（组织架构·第 10 节）——只给老板的「员工与权限」页。管理员：老板指定 + 划范围（哪些部门〔含子部门〕、
// 能不能编辑组织架构 / 导入表格、能给人设哪几项能力、每项额度最多给多少）；管理员不能改自己 / 老板 / 角色 / 停用 / 指定
// 管理员（永不下放）。一键收回三种：收回某人给出去的一切 / 收回某人身上的一切临时与下发 / 收回管理员。后端
// /api/dashboard/org/admins · /api/dashboard/org/revoke（poc_pharma/grant_api.py）：只老板、要再验身 → api 层
// withReauth；旧后端 404 → 提示升级。只被 2.0 外壳（LiquidApp「员工与权限」）引用；两壳拷贝不碰。读不到如实说 + 重试；
// 文字链接改成按钮、下拉与输入框带名字；「变更记录」入口在上面「组织架构」卡里（只老板）。
import { useEffect, useState } from "react";
import { api } from "./api";
import { EXC_CAPS, EXC_QUOTA } from "./orgPhase4";
import { uiConfirm } from "./confirm";
import { t, td, tf } from "./i18n";
import { stripMoney, unitLabel } from "./money";   // E4-2 企业本币：额度单位的符号跟本币；输入里带的符号都剥掉
import { LoadFail, loadErrMsg } from "./panelState";

const KIND_TXT: Record<string, [string, string]> = {
  granted_by: ["收回他给出去的一切", "他给别人下发的能力与额度、他开的临时破例、他交出去的代批全部收回。"],
  granted_to: ["收回他身上的一切临时与下发", "别人给他下发的能力与额度、给他开的临时破例、他当别人的代批人全部收回（老板直接设给他的保留）。"],
  admin: ["收回管理员", "他做过的设置保留（不再算数），可再用「收回他给出去的一切」清掉。"],
};

export default function AdminPanel({ T, dark, demo, members, Section, ping }: {
  T: any; dark: boolean; demo: boolean; members: any[] | null; Section: any; ping: (m: string) => void;
}) {
  const [admins, setAdmins] = useState<any[] | null>(null);
  const [depts, setDepts] = useState<any[]>([]);
  const [outdated, setOutdated] = useState(false);
  const [form, setForm] = useState<any>(null);
  const [rv, setRv] = useState<string>("");
  const [busy, setBusy] = useState(false);
  const [fail, setFail] = useState<string | null>(null);
  const [deptFail, setDeptFail] = useState(false);
  const load = () => {
    if (demo) { setAdmins([]); return; }
    setFail(null);
    api.orgAdmins().then((r: any) => { setAdmins(r?.items || []); setOutdated(false); })
      .catch((e: any) => { if (e?.status === 404) setOutdated(true); else setFail(loadErrMsg(e)); setAdmins(null); });
    api.orgTree().then((r: any) => { setDepts(r?.departments || []); setDeptFail(false); }).catch(() => { setDepts([]); setDeptFail(true); });
  };
  useEffect(load, [demo]);
  const staff = (members || []).filter((m: any) => m && m.role !== "boss" && m.status === "active");
  const muted = { fontSize: 12.5, color: T.ink3 } as const;
  const input = { height: 28, borderRadius: 8, border: `1px solid ${dark ? "rgba(255,255,255,.2)" : "#dcd8e6"}`, padding: "0 8px",
    fontSize: 12.5, background: "transparent", color: T.body } as const;
  const link = (label: string, fn: () => void, danger?: boolean) => (
    <button type="button" className={dark ? undefined : "qk-link"} onClick={fn} disabled={busy}
      style={{ fontSize: 12.5, color: danger ? "#c2410c" : T.acc, cursor: busy ? "default" : "pointer", background: "none", border: "none",
        padding: 0, fontFamily: "inherit", textAlign: "left" }}>{t(label)}</button>
  );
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
  const nameOf = (uid: any) => { const m = (members || []).find((x: any) => String(x.user_id) === String(uid)); return m ? td(m.name || m.account) : ""; };
  const startEdit = (a?: any) => setForm(a ? { user_id: String(a.user_id), ...a.scope, quota_caps: { ...(a.scope?.quota_caps || {}) } }
    : { user_id: "", dept_ids: [], can_edit_org: false, can_import: false, cap_groups: [], quota_caps: {} });
  const toggleIn = (k: "dept_ids" | "cap_groups", v: any) => {
    const cur: any[] = form?.[k] || [];
    setForm({ ...form, [k]: cur.includes(v) ? cur.filter((x) => x !== v) : [...cur, v] });
  };
  const save = () => {
    if (!form?.user_id) { ping(t("请选一位员工")); return; }
    const caps: Record<string, number> = {};
    for (const [k] of EXC_QUOTA) {
      const raw = stripMoney(form.quota_caps?.[k] ?? "").replace(/%/g, "");
      if (raw !== "") { const n = Number(raw); if (!Number.isFinite(n) || n < 0) { ping(t("额度要填一个不小于 0 的数")); return; } caps[k] = n; }
    }
    void run(() => api.orgSetAdmin({ user_id: Number(form.user_id), scope: { dept_ids: form.dept_ids || [],
      can_edit_org: !!form.can_edit_org, can_import: !!form.can_import, cap_groups: form.cap_groups || [], quota_caps: caps } })
      .then((r) => { setForm(null); return r; }), "已保存");
  };
  const revokeAdmin = async (a: any) => {
    if (!(await uiConfirm(tf("收回 {x} 的管理员？他做过的设置保留，但不再算数。", { x: td(a.name) || nameOf(a.user_id) })))) return;
    void run(() => api.orgSetAdmin({ user_id: Number(a.user_id), revoke: true }), "已收回");
  };
  const bulk = async (kind: "granted_by" | "granted_to" | "admin") => {
    if (!rv) { ping(t("请选一位员工")); return; }
    const [label, note] = KIND_TXT[kind];
    if (!(await uiConfirm(`${t(label)}：${nameOf(rv)}？${t(note)}`))) return;
    void run(() => api.orgRevoke(kind, Number(rv)), "已收回");
  };

  const active = (admins || []).filter((a) => a.active);
  return (
    <Section title={t("管理员与一键收回")} extra={<span style={{ fontSize: 12.5, color: T.ink3 }}>{t("只有老板能指定")}</span>}>
      {outdated ? <div style={{ fontSize: 13.5, color: "#b45309", padding: "8px 4px" }}>{t("需要升级服务端后才能指定管理员")}</div>
        : fail !== null ? <LoadFail msg={fail} onRetry={load} />
        : admins == null ? <div style={{ ...muted, padding: "8px 4px" }}>{demo ? t("演示模式 · 登录后可用") : t("正在载入…")}</div> : (<>
          <div style={{ ...muted, padding: "0 4px 8px" }}>
            {t("管理员只能在你划的部门里编辑组织架构、导入表格、给人设个人级能力与额度（不超过你划的上限）；不能改角色、停用员工、指定管理员，不能改自己或老板。全部留痕，随时一键收回。")}
          </div>
          {active.map((a) => (
            <div key={a.user_id} data-admin={a.user_id} style={{ padding: "8px 4px", borderBottom: T.rowLine, fontSize: 13 }}>
              <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap" }}>
                <span style={{ fontWeight: 600 }}>{td(a.name) || nameOf(a.user_id)}</span>
                <span style={muted}>{(a.scope?.dept_ids || []).map((d: number) => td(depts.find((x) => x.dept_id === d)?.path || `#${d}`)).join("、") || t("没划部门")}</span>
                <span style={{ flex: 1 }} />
                {link("改范围", () => startEdit(a))}
                {link("收回", () => void revokeAdmin(a), true)}
              </div>
              <div style={{ ...muted, marginTop: 2 }}>
                {[a.scope?.can_edit_org ? t("可编辑组织架构") : "", a.scope?.can_import ? t("可导入表格") : "",
                  (a.scope?.cap_groups || []).length ? tf("能力 {n} 项", { n: a.scope.cap_groups.length }) : "",
                  Object.keys(a.scope?.quota_caps || {}).length ? tf("额度 {n} 项", { n: Object.keys(a.scope.quota_caps).length }) : ""]
                  .filter(Boolean).join(" · ") || t("只读")}
              </div>
            </div>
          ))}
          {!form ? <div style={{ padding: "8px 4px" }}>{link("指定管理员", () => startEdit())}</div> : (
            <div style={{ border: T.rowLine, borderRadius: 12, padding: "10px 12px", margin: "8px 4px", display: "grid", gap: 8 }}>
              <select value={form.user_id} onChange={(e) => setForm({ ...form, user_id: e.target.value })} style={{ ...input, maxWidth: "100%" }} aria-label={t("选一位员工")}>
                <option value="">{t("选一位员工")}</option>
                {staff.map((m: any) => <option key={m.user_id} value={String(m.user_id)}>{td(m.name || m.account)}</option>)}
              </select>
              <div style={{ fontSize: 12.5 }}>{t("管理范围（部门，含子部门）")}</div>
              <div style={{ display: "flex", gap: 10, flexWrap: "wrap" }}>
                {depts.map((d: any) => (
                  <label key={d.dept_id} style={{ fontSize: 12.5, display: "inline-flex", gap: 4, alignItems: "center" }}>
                    <input type="checkbox" checked={(form.dept_ids || []).includes(d.dept_id)} onChange={() => toggleIn("dept_ids", d.dept_id)} />{td(d.path || d.name)}
                  </label>
                ))}
                {!depts.length && <span style={muted}>{t(deptFail ? "部门暂时读不到，请稍后再试" : "还没有部门：先在「组织架构」里建")}</span>}
              </div>
              <div style={{ display: "flex", gap: 14, flexWrap: "wrap", fontSize: 12.5 }}>
                <label style={{ display: "inline-flex", gap: 4 }}><input type="checkbox" checked={!!form.can_edit_org}
                  onChange={(e) => setForm({ ...form, can_edit_org: e.target.checked })} />{t("可编辑组织架构")}</label>
                <label style={{ display: "inline-flex", gap: 4 }}><input type="checkbox" checked={!!form.can_import}
                  onChange={(e) => setForm({ ...form, can_import: e.target.checked })} />{t("可导入表格")}</label>
              </div>
              <div style={{ fontSize: 12.5 }}>{t("能给人开的能力")}</div>
              <div style={{ display: "flex", gap: 10, flexWrap: "wrap" }}>
                {EXC_CAPS.map(([k, n]) => (
                  <label key={k} style={{ fontSize: 12.5, display: "inline-flex", gap: 4 }}>
                    <input type="checkbox" checked={(form.cap_groups || []).includes(k)} onChange={() => toggleIn("cap_groups", k)} />{t(n)}
                  </label>
                ))}
              </div>
              <div style={{ fontSize: 12.5 }}>{t("每项额度最多能给多少（不填 = 不能给这一项）")}</div>
              <div style={{ display: "flex", gap: 12, flexWrap: "wrap" }}>
                {EXC_QUOTA.map(([k, n, unit]) => (
                  <label key={k} style={{ fontSize: 12.5, display: "inline-flex", gap: 6, alignItems: "center" }}>
                    {t(n)}<input value={form.quota_caps?.[k] ?? ""} inputMode="decimal" style={{ ...input, width: 96 }} aria-label={t(n)}
                      onChange={(e) => setForm({ ...form, quota_caps: { ...form.quota_caps, [k]: e.target.value } })} /><span style={muted}>{unitLabel(unit)}</span>
                  </label>
                ))}
              </div>
              <div style={{ display: "flex", gap: 12 }}>{link("保存", save)}{link("取消", () => setForm(null))}</div>
            </div>
          )}
          <div style={{ borderTop: T.rowLine, marginTop: 8, padding: "10px 4px 0" }}>
            <div style={{ fontSize: 13.5, fontWeight: 600, paddingBottom: 6 }}>{t("一键收回")}</div>
            <div style={{ display: "flex", gap: 10, flexWrap: "wrap", alignItems: "center" }}>
              <select value={rv} onChange={(e) => setRv(e.target.value)} style={{ ...input, maxWidth: "100%" }} aria-label={t("一键收回")}>
                <option value="">{t("选一位员工")}</option>
                {staff.map((m: any) => <option key={m.user_id} value={String(m.user_id)}>{td(m.name || m.account)}</option>)}
              </select>
              {link(KIND_TXT.granted_by[0], () => void bulk("granted_by"), true)}
              {link(KIND_TXT.granted_to[0], () => void bulk("granted_to"), true)}
              {link(KIND_TXT.admin[0], () => void bulk("admin"), true)}
            </div>
            <div style={{ ...muted, paddingTop: 6 }}>{t("每次收回都留痕，可在上面「组织架构」里点「变更记录」查看。")}</div>
          </div>
        </>)}
    </Section>
  );
}
