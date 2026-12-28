// 能力权限（c「老板来确认给经理什么权限，老板来确认给其他员工什么权限」）老板按角色勾选每项能力；也可以单独给某个人设置
// （跟随角色 / 允许 / 不允许·个人优先）。后端 /api/dashboard/capabilities*（poc_pharma/capability_api.py）；改动要再验
// 身份 → withReauth。组织架构：mode="grant" = 上级 / 管理员给团队或范围里的人设**个人级**（后端 /api/dashboard/grants*·
// 只出他能管的人·「允许」只在他自己整组都有 / 老板划给他时可点·老板直接设过的那一项显示「老板设定」锁）；老板模式下个人
// 设置标出「来自上级 / 管理员」。旧后端 404 → 提示升级（照额度面板）；读不到如实说 + 重试；再验身取消不报错；409 / 404
// （别处刚改过）重新加载；选项按钮带 aria-pressed、「恢复出厂」改成按钮。
import { useEffect, useState } from "react";
import { api } from "./api";
import { t, td, tf } from "./i18n";
import { LoadFail, loadErrMsg } from "./panelState";

const ROLES: Array<[string, string]> = [["manager", "经理"], ["sales", "销售"], ["ops", "运营"], ["default", "只读"]];

type Cap = {
  groups: { key: string; name: string; desc: string }[];
  roles: Record<string, Record<string, { on: boolean; custom: boolean; factory?: string }>>;
  people: Record<string, Record<string, boolean>>;
  rbac_on?: boolean;
};

export default function CapabilityPanel({ T, dark, demo, members, Section, GToggle, ping, mode }: {
  T: any; dark: boolean; demo: boolean; members: any[] | null; Section: any; GToggle: any; ping: (m: string) => void;
  mode?: "grant";
}) {
  const grant = mode === "grant";
  const [cap, setCap] = useState<Cap | null>(null);
  const [gv, setGv] = useState<any>(null);   // 下发模式的数据（GET /api/dashboard/grants）
  const [who, setWho] = useState<string>("");
  const [busy, setBusy] = useState(false);
  const [outdated, setOutdated] = useState(false);
  const [fail, setFail] = useState<string | null>(null);
  const onFail = (e: any) => { if (e?.status === 404) setOutdated(true); else setFail(loadErrMsg(e)); };
  const load = () => {
    if (demo) return;
    setFail(null);
    if (grant) { api.grantsView().then((r: any) => { setGv(r); setOutdated(false); }).catch((e: any) => { onFail(e); setGv(null); }); return; }
    api.capabilities().then((r: any) => { setCap(r); setOutdated(false); }).catch((e: any) => { onFail(e); setCap(null); });
  };
  useEffect(load, [demo, grant]);
  const staff = (members || []).filter((m: any) => m && m.role !== "boss" && m.status !== "pending");
  const nameOf = (uid: any) => { const m = (members || []).find((x: any) => String(x.user_id) === String(uid)); return m ? td(m.name || m.account) : t("同事"); };

  const save = async (run: () => Promise<any>) => {
    if (busy) return;
    setBusy(true);
    try { await run(); ping(t("已保存")); load(); }
    catch (e: any) {
      if (e?.cancelled) return;                        // 再验身点了取消：什么都没改，不报错
      ping(td(e?.detail || t("保存失败，请重试")));
      if (e?.status === 409 || e?.status === 404) load();   // 别处刚改过 / 人已不在：按最新的重新显示
    }
    finally { setBusy(false); }
  };

  const cell = { flex: "0 0 64px", display: "flex", justifyContent: "center" } as const;
  const tag = (txt: string, lock?: boolean) => (
    <span style={{ fontSize: 11, padding: "1px 6px", borderRadius: 6, border: "1px solid rgba(0,0,0,.12)", color: lock ? "#b45309" : T.ink3 }}>{txt}</span>
  );
  const optBtn = (on: boolean, label: string, disabled: boolean, fn: () => void) => (
    <button key={label} type="button" disabled={disabled || busy} aria-pressed={on} onClick={() => { if (!on && !disabled) fn(); }}
      style={{ height: 28, padding: "0 10px", borderRadius: 8, fontSize: 12.5, cursor: on || disabled ? "default" : "pointer", opacity: disabled && !on ? .45 : 1,
        border: `1px solid ${on ? (dark ? T.acc : "#6d28d9") : (dark ? "rgba(255,255,255,.2)" : "#dcd8e6")}`,
        background: on ? (dark ? T.accSoft : "#f1ecfd") : "transparent", color: on ? (dark ? T.acc : "#6d28d9") : T.ink2 }}>{t(label)}</button>
  );
  if (grant) {
    const people: any[] = gv?.people || [];
    const p = people.find((x: any) => String(x.user_id) === who);
    return (
      <Section title={t("给下属设能力")} extra={<span style={{ fontSize: 12.5, color: T.ink3 }}>{t("只能设个人级")}</span>}>
        <div style={{ fontSize: 12.5, color: T.ink3, padding: "0 4px 8px" }}>
          {t("只能给你团队里（或老板划给你管的部门里）的人单独设置；「允许」只能开你自己整组都能用的（管理员按老板划的范围）；关可以随便关。老板直接设过的那一项改不了。你自己的权限被调低，你开出去的也会跟着变。")}
        </div>
        {outdated ? <div style={{ fontSize: 13.5, color: "#b45309", padding: "8px 4px" }}>{t("需要升级服务端后才能设置能力权限")}</div>
          : fail !== null ? <LoadFail msg={fail} onRetry={load} />
          : !gv ? <div style={{ fontSize: 13.5, color: T.ink3, padding: "8px 4px" }}>{demo ? t("演示模式 · 登录后可用") : t("正在载入…")}</div> : (<>
          <select value={who} onChange={(e) => setWho(e.target.value)} aria-label={t("选一位员工")}
            style={{ height: 32, borderRadius: 8, border: `1px solid ${dark ? "rgba(255,255,255,.2)" : "#dcd8e6"}`, background: "transparent", color: T.body, padding: "0 10px", fontSize: 13 }}>
            <option value="">{t("选一位员工")}</option>
            {people.map((m: any) => <option key={m.user_id} value={String(m.user_id)}>{td(m.name)}</option>)}
          </select>
          {!people.length && <div style={{ fontSize: 12.5, color: T.ink3, padding: "8px 4px" }}>{t("现在没有你能设置的人")}</div>}
          {p && (gv.groups || []).map((g: any) => {
            const st = p.capabilities?.[g.key];
            const v = st ? !!st.allowed : null;
            const locked = !!st?.locked;
            return (
              <div key={g.key} data-grant-cap={g.key} style={{ display: "flex", alignItems: "center", gap: 8, padding: "8px 4px", borderBottom: T.rowLine, flexWrap: "wrap" }}>
                <span style={{ flex: 1, fontSize: 13.5, minWidth: 140 }}>{td(g.name)}</span>
                {locked && tag(t("老板设定"), true)}
                {st && !locked && st.source === "granted" && tag(tf("来自 {x}", { x: td(st.by_name) }))}
                {optBtn(v === null, "跟随角色", locked, () => void save(() => api.grantSetCapability(Number(who), g.key, null)))}
                {optBtn(v === true, "允许", locked || !g.can_allow, () => void save(() => api.grantSetCapability(Number(who), g.key, true)))}
                {optBtn(v === false, "不允许", locked, () => void save(() => api.grantSetCapability(Number(who), g.key, false)))}
              </div>
            );
          })}
        </>)}
      </Section>
    );
  }
  return (
    <Section title={t("能力权限")} extra={<span style={{ fontSize: 12.5, color: T.ink3 }}>{t("老板永远全部能用")}</span>}>
      <div style={{ fontSize: 12.5, color: T.ink3, padding: "0 4px 8px" }}>
        {t("老板勾选每个角色能让 AI 同事做什么；单独给某个人设置时，以个人设置为准")}
        {" "}{t("（只管 AI 同事能替谁做什么；页面上能看什么仍按角色）")}
      </div>
      {cap && cap.rbac_on === false && (
        <div style={{ fontSize: 12.5, color: "#b45309", padding: "0 4px 10px" }}>
          {t("「权限管控」现在关着——这里的设置要打开它才生效（在「权限开关」里）")}
        </div>
      )}
      {outdated ? <div style={{ fontSize: 13.5, color: "#b45309", padding: "8px 4px" }}>{t("需要升级服务端后才能设置能力权限")}</div>
        : fail !== null ? <LoadFail msg={fail} onRetry={load} />
        : !cap ? (
        <div style={{ fontSize: 13.5, color: T.ink3, padding: "8px 4px" }}>{demo ? t("演示模式 · 登录后可用") : t("正在载入…")}</div>
      ) : (<>
        <div style={{ display: "flex", alignItems: "center", gap: 6, padding: "6px 4px", fontSize: 12.5, color: T.ink3, borderBottom: T.rowLine }}>
          <span style={{ flex: 1 }} />
          {ROLES.map(([rk, rl]) => <span key={rk} style={cell}>{t(rl)}</span>)}
        </div>
        {cap.groups.map((g) => (
          <div key={g.key} data-cap={g.key} style={{ display: "flex", alignItems: "center", gap: 6, padding: "9px 4px", borderBottom: T.rowLine }}>
            <div style={{ flex: 1, minWidth: 0 }}>
              <div style={{ fontSize: 14, fontWeight: 600 }}>{td(g.name)}</div>
              <div style={{ fontSize: 12, color: T.ink3, marginTop: 2 }}>{td(g.desc)}</div>
            </div>
            {ROLES.map(([rk]) => {
              const st = cap.roles?.[rk]?.[g.key] || { on: false, custom: false };
              return (
                <span key={rk} style={{ ...cell, flexDirection: "column", alignItems: "center", gap: 2 }}>
                  <GToggle on={!!st.on} onClick={() => void save(() => api.setRoleCapability(rk, g.key, !st.on))} />
                  {!st.custom && st.factory === "partial" && (
                    <span title={t("出厂只开了这一组里的一部分；打开=整组全部放开")} style={{ fontSize: 11, color: T.ink3 }}>{t("出厂部分")}</span>
                  )}
                  {st.custom && (
                    <button type="button" className={dark ? undefined : "qk-link"} disabled={busy} onClick={() => void save(() => api.setRoleCapability(rk, g.key, null))}
                      style={{ fontSize: 11, color: T.acc, cursor: "pointer", background: "none", border: "none", padding: 0, fontFamily: "inherit" }}>{t("恢复出厂")}</button>
                  )}
                </span>
              );
            })}
          </div>
        ))}
        <div style={{ paddingTop: 14 }}>
          <div style={{ fontSize: 13.5, fontWeight: 600, padding: "0 4px 6px" }}>{t("单独给某个人设置")}</div>
          <select value={who} onChange={(e) => setWho(e.target.value)} aria-label={t("选一位员工")}
            style={{ height: 32, borderRadius: 8, border: `1px solid ${dark ? "rgba(255,255,255,.2)" : "#dcd8e6"}`, background: "transparent", color: T.body, padding: "0 10px", fontSize: 13, maxWidth: "100%" }}>
            <option value="">{t("选一位员工")}</option>
            {staff.map((m: any) => <option key={m.user_id} value={String(m.user_id)}>{td(m.name || m.account)}</option>)}
          </select>
          {who && cap.groups.map((g) => {
            const v = cap.people?.[who]?.[g.key];
            const opts: Array<[boolean | null, string]> = [[null, "跟随角色"], [true, "允许"], [false, "不允许"]];
            const by = (cap as any).granted?.[who]?.[g.key];   // 上级 / 管理员下发的（老板再改 = 变成老板设定）
            return (
              <div key={g.key} style={{ display: "flex", alignItems: "center", gap: 8, padding: "8px 4px", borderBottom: T.rowLine, flexWrap: "wrap" }}>
                <span style={{ flex: "1 1 140px", minWidth: 0, fontSize: 13.5 }}>{td(g.name)}</span>
                {by != null && tag(tf("来自 {x}", { x: nameOf(by) }))}
                {opts.map(([ov, lb]) => {
                  const on = (v === undefined ? null : v) === ov;
                  return (
                    <button key={lb} type="button" aria-pressed={on} disabled={busy} onClick={() => { if (!on) void save(() => api.setPersonCapability(Number(who), g.key, ov)); }}
                      style={{ height: 28, padding: "0 10px", borderRadius: 8, fontSize: 12.5, cursor: on ? "default" : "pointer",
                        border: `1px solid ${on ? (dark ? T.acc : "#6d28d9") : (dark ? "rgba(255,255,255,.2)" : "#dcd8e6")}`,
                        background: on ? (dark ? T.accSoft : "#f1ecfd") : "transparent", color: on ? (dark ? T.acc : "#6d28d9") : T.ink2 }}>
                      {t(lb)}
                    </button>
                  );
                })}
              </div>
            );
          })}
        </div>
      </>)}
    </Section>
  );
}
