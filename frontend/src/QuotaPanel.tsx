// 额度（组织架构·第 5.3 / 12.3 节）老板给每个角色、或单独给某个人，设几项能算出数的上限（单笔成交金额 / 让价幅度 / 改正
// 常价幅度 / 客情单笔）：额度内照办，超了自动变审批单往上送；同一个数也是他在逐级审批里能批多大。没设 = 照原来的规则。
// 价格红线（受管制品类价格、低于出厂价、毛利下限、出厂价可见）永远只老板，不受额度影响。只被 2.0 外壳（LiquidApp「员工
// 与权限」）引用；两壳拷贝（LiquidModules / ModuleDetail）不碰。后端 /api/dashboard/quota*（poc_pharma/quota_api.py）：
// 只老板；改动要再验身 → api 层 withReauth；旧后端 404 → 提示升级。组织架构：mode="grant" = 上级 / 管理员给团队或范围里
// 的人设**个人额度**（后端 /api/dashboard/grants*·不能超过你自己此刻的额度 /老板划的上限·老板直接设过的显示「老板设定」
// 锁）；老板模式下个人额度标出「来自上级 / 管理员」。读不到如实说 + 重试（原来一直「正在载入…」）；409 / 404 重新加载；
// 「保存 / 清除」改成按钮。
import { useEffect, useState } from "react";
import { api } from "./api";
import { t, td, tf } from "./i18n";
import { moneySym, stripMoney, useCurrency } from "./money";   // E4-2 企业本币：金额额度的符号跟本币（人民币 = 改前「¥」）
import { LoadFail, loadErrMsg } from "./panelState";

const ROLES: Array<[string, string]> = [["manager", "经理"], ["sales", "销售"], ["ops", "运营"], ["default", "只读"]];

type Item = { key: string; name: string; unit: string; desc: string; max: number | null };
type PersonItem = { set: number; granted_by: number | null; effective: number | null; source: string };
type View = {
  items: Item[]; roles: Record<string, Record<string, number>>; people: Record<string, Record<string, PersonItem>>;
  gift_cap: number; enabled: boolean; autopass?: boolean;
};

const show = (it: Item, v: number | null | undefined): string => {
  if (v === null || v === undefined) return "";
  if (it.unit === "pct") return `${Number(v)}%`;
  return `${moneySym()}${Number(v).toLocaleString()}`;
};

export default function QuotaPanel({ T, dark, demo, members, Section, ping, mode }: {
  T: any; dark: boolean; demo: boolean; members: any[] | null; Section: any; ping: (m: string) => void; mode?: "grant";
}) {
  useCurrency();
  const grant = mode === "grant";
  const [view, setView] = useState<View | null>(null);
  const [gv, setGv] = useState<any>(null);
  const [outdated, setOutdated] = useState(false);
  const [draft, setDraft] = useState<Record<string, string>>({});
  const [who, setWho] = useState<string>("");
  const [busy, setBusy] = useState(false);
  const [fail, setFail] = useState<string | null>(null);
  const load = () => {
    if (demo) return;
    setFail(null);
    if (grant) {
      api.grantsView().then((r: any) => { setGv(r); setOutdated(false); })
        .catch((e: any) => { if (e?.status === 404) setOutdated(true); else setFail(loadErrMsg(e)); setGv(null); });
      return;
    }
    api.quotaView().then((r: any) => { setView(r); setOutdated(false); })
      .catch((e: any) => { if (e?.status === 404) setOutdated(true); else setFail(loadErrMsg(e)); setView(null); });
  };
  useEffect(load, [demo, grant]);
  const nameOf = (uid: any) => { const m = (members || []).find((x: any) => String(x.user_id) === String(uid)); return m ? td(m.name || m.account) : t("同事"); };
  const staff = (members || []).filter((m: any) => m && m.role !== "boss" && m.status !== "pending");

  const save = async (key: string, run: () => Promise<any>) => {
    if (busy) return;
    setBusy(true);
    try {
      await run(); ping(t("已保存"));
      setDraft((d) => { const n = { ...d }; delete n[key]; return n; });
      load();
    } catch (e: any) {
      if (!e?.cancelled) {
        ping(td(e?.detail || t("保存失败，请重试")));
        if (e?.status === 409 || e?.status === 404) load();
      }
    }
    finally { setBusy(false); }
  };
  const num = (s: string): number | null => {
    const v = Number(stripMoney(s).replace(/%/g, ""));   // E4-2：输入里带的任何本币符号 / 代码都剥掉（原来只认「¥」）
    return s.trim() !== "" && Number.isFinite(v) && v >= 0 ? v : null;
  };
  const input = { width: 92, height: 26, borderRadius: 8, border: `1px solid ${dark ? "rgba(255,255,255,.2)" : "#dcd8e6"}`,
    padding: "0 8px", fontSize: 12.5, background: "transparent", color: T.body } as const;
  const muted = { fontSize: 12, color: T.ink3 } as const;
  const link = (label: string, fn: () => void) => (
    <button type="button" className={dark ? undefined : "qk-link"} onClick={fn} disabled={busy}
      style={{ fontSize: 11.5, color: T.acc, cursor: busy ? "default" : "pointer", background: "none", border: "none", padding: 0, fontFamily: "inherit" }}>{t(label)}</button>
  );

  // 一格：当前值（没设 = 空）+ 改了才出现「保存」，设过的有「清除」
  const cell = (key: string, it: Item, cur: number | null | undefined, onSet: (v: number | null) => Promise<any>, hint?: string) => {
    const d = draft[key];
    const val = d !== undefined ? d : (cur === null || cur === undefined ? "" : String(cur));
    const dirty = d !== undefined && d.trim() !== (cur === null || cur === undefined ? "" : String(cur));
    return (
      <span style={{ display: "inline-flex", flexDirection: "column", alignItems: "flex-start", gap: 3 }}>
        <input value={val} placeholder={hint || t("未设")} inputMode="decimal" aria-label={td(it.name)}
          onChange={(e) => setDraft((x) => ({ ...x, [key]: e.target.value }))} style={input} />
        <span style={{ display: "flex", gap: 8 }}>
          {dirty && link("保存", () => { const v = num(val); if (v === null) { ping(t("额度要填一个不小于 0 的数")); return; } void save(key, () => onSet(v)); })}
          {!dirty && cur !== null && cur !== undefined && link("清除", () => void save(key, () => onSet(null)))}
        </span>
      </span>
    );
  };

  const tag = (txt: string, lock?: boolean) => (
    <span style={{ fontSize: 11, padding: "1px 6px", borderRadius: 6, border: "1px solid rgba(0,0,0,.12)", color: lock ? "#b45309" : T.ink3 }}>{txt}</span>
  );
  if (grant) {
    const people: any[] = gv?.people || [];
    const p = people.find((x: any) => String(x.user_id) === who);
    return (
      <Section title={t("给下属设额度")} extra={<span style={{ fontSize: 12.5, color: T.ink3 }}>{t("只能设个人级")}</span>}>
        <div style={{ fontSize: 12.5, color: T.ink3, padding: "0 4px 8px" }}>
          {t("只能给你团队里（或老板划给你管的部门里）的人设，而且不能超过你自己此刻的额度（管理员不超过老板划的上限）；老板直接设过的改不了。你自己的额度被调低，你给出去的也会跟着收紧。")}
        </div>
        {outdated ? <div style={{ fontSize: 13.5, color: "#b45309", padding: "8px 4px" }}>{t("需要升级服务端后才能设置额度")}</div>
          : fail !== null ? <LoadFail msg={fail} onRetry={load} />
          : !gv ? <div style={{ fontSize: 13.5, color: T.ink3, padding: "8px 4px" }}>{demo ? t("演示模式 · 登录后可用") : t("正在载入…")}</div> : (<>
            <select value={who} onChange={(e) => setWho(e.target.value)} aria-label={t("选一位员工")}
              style={{ height: 32, borderRadius: 8, border: `1px solid ${dark ? "rgba(255,255,255,.2)" : "#dcd8e6"}`, background: "transparent", color: T.body, padding: "0 10px", fontSize: 13 }}>
              <option value="">{t("选一位员工")}</option>
              {people.map((m: any) => <option key={m.user_id} value={String(m.user_id)}>{td(m.name)}</option>)}
            </select>
            {p && (gv.items || []).map((it: any) => {
              const q = p.quotas?.[it.key];
              const locked = !!q?.locked;
              const capTxt = it.my_cap == null ? "" : tf("你最多能给 {x}", { x: show(it, it.my_cap) });
              return (
                <div key={it.key} data-grant-quota={it.key} style={{ display: "flex", alignItems: "center", gap: 10, padding: "8px 4px", borderBottom: T.rowLine, flexWrap: "wrap" }}>
                  <span style={{ flex: 1, fontSize: 13.5, minWidth: 140 }}>{td(it.name)}</span>
                  {locked && tag(t("老板设定"), true)}
                  {q && !locked && q.source === "granted" && tag(tf("来自 {x}", { x: td(q.by_name) }))}
                  {q?.effective != null && <span style={{ fontSize: 12, color: T.ink3 }}>{tf("现在生效 {x}", { x: show(it, q.effective) })}</span>}
                  {locked ? <span style={{ fontSize: 12.5, color: T.ink3 }}>{show(it, q?.set)}</span>
                    : cell(`g:${who}:${it.key}`, it, q?.granted_by != null ? q?.set : null,
                      (v) => api.grantSetQuota(Number(who), it.key, v), capTxt || t("未设"))}
                </div>
              );
            })}
          </>)}
      </Section>
    );
  }
  return (
    <Section title={t("额度")} extra={<span style={{ fontSize: 12.5, color: T.ink3 }}>{t("老板不受额度限制")}</span>}>
      <div style={{ fontSize: 12.5, color: T.ink3, padding: "0 4px 8px" }}>
        {t("能算出数的几项，给每个角色或某个人设一个上限：额度内照办，超了自动变审批单往上送；同一个数也是他在逐级审批里能批多大。没设 = 照原来的规则。")}
        {" "}{t("价格红线（受管制品类价格、低于出厂价、毛利率下限、出厂价可见）永远只老板，不受额度影响。")}
      </div>
      {outdated ? <div style={{ fontSize: 13.5, color: "#b45309", padding: "8px 4px" }}>{t("需要升级服务端后才能设置额度")}</div>
        : fail !== null ? <LoadFail msg={fail} onRetry={load} />
        : !view ? <div style={{ fontSize: 13.5, color: T.ink3, padding: "8px 4px" }}>{demo ? t("演示模式 · 登录后可用") : t("正在载入…")}</div>
        : (<>
          {view.enabled === false && (
            <div style={{ fontSize: 12.5, color: "#b45309", padding: "0 4px 10px" }}>{t("组织架构总闸现在关着——这里的额度暂时不生效")}</div>
          )}
          <div style={{ ...muted, padding: "0 4px 8px" }}>
            {t(view.autopass ? "额度内免审批：已打开（只认金额线·在「组织架构 → 审批设置」里开关）"
              : "额度内免审批：没打开（在「组织架构 → 审批设置」里开关）")}
          </div>
          <div style={{ overflowX: "auto" }}>
            {view.items.map((it) => (
              <div key={it.key} data-quota={it.key} style={{ display: "flex", alignItems: "flex-start", gap: 10, padding: "9px 4px", borderBottom: T.rowLine, minWidth: 560 }}>
                <div style={{ flex: 1, minWidth: 150 }}>
                  <div style={{ fontSize: 14, fontWeight: 600 }}>{td(it.name)}<span style={{ ...muted, fontWeight: 400 }}>{it.unit === "pct" ? " · %" : ` · ${moneySym()}`}</span></div>
                  <div style={{ ...muted, marginTop: 2 }}>{td(it.desc)}</div>
                  {it.key === "gift_spend" && <div style={{ ...muted, marginTop: 2 }}>{t("系统上限")} {show(it, view.gift_cap)}</div>}
                </div>
                {ROLES.map(([rk, rl]) => (
                  <div key={rk} style={{ flex: "0 0 100px" }}>
                    <div style={{ ...muted, paddingBottom: 3 }}>{t(rl)}</div>
                    {cell(`r:${rk}:${it.key}`, it, view.roles?.[rk]?.[it.key], (v) => api.setRoleQuota(rk, it.key, v))}
                  </div>
                ))}
              </div>
            ))}
          </div>
          <div style={{ paddingTop: 14 }}>
            <div style={{ fontSize: 13.5, fontWeight: 600, padding: "0 4px 6px" }}>{t("单独给某个人设置")}</div>
            <select value={who} onChange={(e) => setWho(e.target.value)} aria-label={t("选一位员工")}
              style={{ height: 32, borderRadius: 8, border: `1px solid ${dark ? "rgba(255,255,255,.2)" : "#dcd8e6"}`, background: "transparent", color: T.body, padding: "0 10px", fontSize: 13, maxWidth: "100%" }}>
              <option value="">{t("选一位员工")}</option>
              {staff.map((m: any) => <option key={m.user_id} value={String(m.user_id)}>{td(m.name || m.account)}</option>)}
            </select>
            {who && view.items.map((it) => {
              const p = view.people?.[who]?.[it.key];
              const m = staff.find((x: any) => String(x.user_id) === who);
              const roleV = m ? view.roles?.[String(m.role || "")]?.[it.key] : undefined;
              const hint = roleV !== undefined ? `${t("跟随角色")} ${show(it, roleV)}` : t("跟随角色");
              return (
                <div key={it.key} style={{ display: "flex", alignItems: "center", gap: 10, padding: "8px 4px", borderBottom: T.rowLine, flexWrap: "wrap" }}>
                  <span style={{ flex: "1 1 140px", minWidth: 0, fontSize: 13.5 }}>{td(it.name)}</span>
                  {p && p.granted_by != null && tag(tf("来自 {x}", { x: nameOf(p.granted_by) }))}
                  {cell(`u:${who}:${it.key}`, it, p ? p.set : null, (v) => api.setPersonQuota(Number(who), it.key, v), hint)}
                </div>
              );
            })}
            {who && <div style={{ ...muted, padding: "6px 4px 0" }}>{t("个人设置优先于角色设置；清除后跟随角色。")}</div>}
          </div>
        </>)}
    </Section>
  );
}
