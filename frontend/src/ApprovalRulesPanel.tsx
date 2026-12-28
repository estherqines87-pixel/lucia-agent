// C6-4 审批规则积木 + C6-6 会签——2.0 外壳「员工与权限」里的「审批规则」（只老板）。老板设「条件 → 动作」：条件只许五种
// （金额区间 / 客户类别 / 产品类别 / 部门 / 单子类型），动作只许三种（指定审批人 / 追加一级 / 需要会签）。先试后用：「
// 试算」拿近 30 天的单子算一遍（规则试算·只读），满意了再「保存」（再验身）；停用 / 恢复也在这里。永不下放的单（删除账
// 户 / 对外发布 / 价格红线）与涉及受管制品类的单不受规则影响——后端兜底，这里只说明。读不到分三态：404＝需要升级服务端 /
// 其它＝LoadFail / 读到才显示。不用原生 prompt / confirm / alert。
import { useEffect, useState } from "react";
import { api } from "./api";
import { uiConfirm } from "./confirm";
import { t, td, tf } from "./i18n";
import { stripMoney } from "./money";   // E4-2：金额输入里带的本币符号 / 代码都剥掉
import { iso } from "./isolationApi";
import { LoadFail, loadErrMsg } from "./panelState";

type Opt = { people: Array<{ user_id: number; name: string; boss: boolean }>; depts: Array<{ dept_id: number; name: string }>;
  kinds: Array<{ key: string; name: string }>; actions: Array<{ key: string; name: string }>;
  customer_classes: string[]; product_classes: string[] };

const ACTION_HINT: Record<string, string> = {
  assign: "交给这一位批：他的额度够就能终审，不够就同意后交老板",
  add_level: "这一位先过目：只能同意后往上送或驳回，不能终审",
  countersign: "这几位依次都同意才往下走，任何一位驳回整单驳回；回执写清谁批了谁没批",
};

export default function ApprovalRulesPanel({ T, dark, demo, Section, ping }: {
  T: any; dark: boolean; demo: boolean; Section: any; ping: (m: string) => void;
}) {
  const [data, setData] = useState<any>(null);
  const [outdated, setOutdated] = useState(false);
  const [fail, setFail] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [adding, setAdding] = useState(false);
  const [action, setAction] = useState("countersign");
  const [who, setWho] = useState<number[]>([]);
  const [amin, setAmin] = useState("");
  const [amax, setAmax] = useState("");
  const [cust, setCust] = useState<string[]>([]);
  const [prod, setProd] = useState<string[]>([]);
  const [dept, setDept] = useState<number[]>([]);
  const [kinds, setKinds] = useState<string[]>([]);
  const [name, setName] = useState("");
  const [sim, setSim] = useState<any>(null);

  const load = () => {
    if (demo) return;
    setFail(null);
    api.govRules().then((r: any) => { setData(r); setOutdated(false); })
      .catch((e: any) => { if (e?.status === 404) setOutdated(true); else setFail(loadErrMsg(e)); setData(null); });
  };
  useEffect(load, [demo]);
  const opt: Opt | null = data?.options || null;

  const reset = () => { setWho([]); setAmin(""); setAmax(""); setCust([]); setProd([]); setDept([]); setKinds([]); setName(""); setSim(null); };
  const num = (s: string): number | null => {
    const v = Number(stripMoney(s));   // E4-2：原来只认「¥」，马币企业填「RM5000」会认不出
    return s.trim() !== "" && Number.isFinite(v) && v >= 0 ? v : null;
  };
  const rule = () => ({
    name, action, approver_uids: who, sort_no: 0,
    cond: { amount_min: num(amin), amount_max: num(amax), customer_class: cust, product_class: prod, dept_ids: dept, kinds },
  });
  const toggle = <V,>(list: V[], v: V, set: (x: V[]) => void, single?: boolean) => {
    set(list.includes(v) ? list.filter((x) => x !== v) : single ? [v] : [...list, v]);
    setSim(null);
  };
  const run = async (fn: () => Promise<any>, ok: string) => {
    if (busy) return;
    if (demo) { ping(t("演示模式下不会真的执行")); return; }
    setBusy(true);
    try { await fn(); ping(t(ok)); }
    catch (e: any) { if (!e?.cancelled) ping(td(e?.detail || "") || t("操作没成功，请稍后再试")); }
    finally { setBusy(false); }
  };
  const trial = () => run(async () => {
    setSim(await iso.ruleSimulate([{ kind: "approval_rule", op: "add", rule: rule() }]));
  }, "试算完成");
  const save = () => run(async () => {
    await api.govSaveRule({ ...rule(), enabled: true }); reset(); setAdding(false); load();
  }, "已保存");
  const flip = async (r: any) => {
    if (r.enabled && !(await uiConfirm(t("停用这条审批规则？在途的单下一次重算时按停用后的规则走。")))) return;
    void run(async () => {
      await api.govSaveRule({ rule_id: r.rule_id, name: r.name, action: r.action, approver_uids: r.approver_uids,
        cond: r.cond, sort_no: r.sort_no, enabled: !r.enabled });
      load();
    }, r.enabled ? "已停用" : "已恢复");
  };

  const chip = (on: boolean, label: string, onClick: () => void, key: string | number) => (
    <button key={key} type="button" onClick={onClick} aria-pressed={on}
      style={{ fontSize: 12.5, padding: "3px 10px", borderRadius: 999, cursor: "pointer", fontFamily: "inherit",
        border: `1px solid ${on ? T.acc : dark ? "rgba(255,255,255,.2)" : "#dcd8e6"}`, background: on ? (dark ? "rgba(139,92,246,.2)" : "#f2edfc") : "transparent",
        color: on ? T.acc : T.body }}>{label}</button>
  );
  const input = { width: 120, height: 28, borderRadius: 8, border: `1px solid ${dark ? "rgba(255,255,255,.2)" : "#dcd8e6"}`,
    padding: "0 8px", fontSize: 12.5, background: "transparent", color: T.body, fontFamily: "inherit" } as const;
  const muted = { fontSize: 12, color: T.ink3 } as const;
  const lab = (s: string) => <div style={{ fontSize: 12.5, fontWeight: 600, padding: "10px 0 6px" }}>{t(s)}</div>;
  const btn = (label: string, onClick: () => void, pri?: boolean, disabled?: boolean) => (
    <button type="button" onClick={onClick} disabled={busy || disabled}
      className={pri ? "qk-pri" : "qk-obtn"}
      style={{ height: 30, padding: "0 12px", borderRadius: 8, fontSize: 12.5, cursor: busy || disabled ? "default" : "pointer", fontFamily: "inherit",
        border: pri ? "1px solid transparent" : "1px solid #d9d5e3", background: pri ? T.acc : "#fff", color: pri ? "#fff" : "#2a2733",
        opacity: busy || disabled ? 0.55 : 1 }}>{t(label)}</button>
  );
  const single = action !== "countersign";

  return (
    <Section title={t("审批规则")} extra={<span style={{ fontSize: 12.5, color: T.ink3 }}>{t("只老板 · 改动要再验身")}</span>}>
      <div style={{ fontSize: 12.5, color: T.ink3, padding: "0 4px 8px" }}>
        {t("按条件指定谁来批：金额、客户类别、产品类别、部门、单子类型，选几样就要同时满足。最后一级永远是额度够的人或老板。")}
        {" "}{t("删除账户、对外发布、价格红线和涉及受管制品类的单不受规则影响。没设规则 = 照原来的审批路线。")}
      </div>
      {outdated ? <div style={{ fontSize: 13.5, color: "#b45309", padding: "8px 4px" }}>{t("需要升级服务端后才能设置审批规则")}</div>
        : fail !== null ? <LoadFail msg={fail} onRetry={load} />
        : !data ? <div style={{ fontSize: 13.5, color: T.ink3, padding: "8px 4px" }}>{demo ? t("演示模式 · 登录后可用") : t("正在载入…")}</div>
        : (<>
          {data.enabled === false && <div style={{ fontSize: 12.5, color: "#b45309", padding: "0 4px 8px" }}>{t("审批规则的总闸现在关着——这里的规则暂时不生效")}</div>}
          {!data.has_org && <div style={{ fontSize: 12.5, color: "#b45309", padding: "0 4px 8px" }}>{t("先在「组织架构」里设好部门和上下级，规则里的审批人得在组织里。")}</div>}
          {(data.items || []).map((r: any, i: number) => (
            <div key={r.rule_id} data-rule={r.rule_id} style={{ display: "flex", alignItems: "center", gap: 10, padding: "9px 4px", borderTop: i ? T.rowLine : "none", flexWrap: "wrap" }}>
              <div style={{ flex: "1 1 260px", minWidth: 0 }}>
                <div style={{ fontSize: 13.5, fontWeight: 600, opacity: r.enabled ? 1 : 0.55 }}>{td(r.name)}</div>
                <div style={{ ...muted, marginTop: 2, wordBreak: "break-word" }}>{td(r.text)}</div>
              </div>
              <span style={{ fontSize: 11.5, padding: "1px 7px", borderRadius: 6, border: "1px solid rgba(0,0,0,.12)", color: r.enabled ? T.acc : T.ink3 }}>
                {r.enabled ? t("生效中") : t("已停用")}</span>
              {btn(r.enabled ? "停用" : "恢复", () => void flip(r))}
            </div>
          ))}
          {!(data.items || []).length && !adding && <div style={{ ...muted, padding: "6px 4px" }}>{t("还没有审批规则，审批照原来的路线走。")}</div>}
          {!adding ? <div style={{ paddingTop: 10 }}>{btn("新增规则", () => { reset(); setAdding(true); }, true, !data.has_org)}</div> : opt && (
            <div style={{ marginTop: 10, padding: "10px 12px", borderRadius: 14, border: dark ? "1px solid rgba(255,255,255,.12)" : "1px solid #ebe9f1" }}>
              {lab("动作")}
              <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                {opt.actions.map((a) => chip(action === a.key, t(a.name), () => { setAction(a.key); setWho([]); setSim(null); }, a.key))}
              </div>
              <div style={{ ...muted, paddingTop: 4 }}>{t(ACTION_HINT[action] || "")}</div>
              {lab(single ? "审批人（选一位）" : "会签的人（按顺序选 2 到 10 位）")}
              <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                {opt.people.filter((p) => action === "assign" || !p.boss).map((p) =>
                  chip(who.includes(p.user_id), (single ? "" : who.includes(p.user_id) ? `${who.indexOf(p.user_id) + 1}. ` : "") + (p.boss ? t("老板") : td(p.name)),
                    () => toggle(who, p.user_id, setWho, single), p.user_id))}
              </div>
              {lab("条件（至少选一样）")}
              <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap" }}>
                <span style={muted}>{t("金额 ≥")}</span>
                <input value={amin} onChange={(e) => { setAmin(e.target.value); setSim(null); }} inputMode="decimal" placeholder={t("不限")} aria-label={t("金额下限")} style={input} />
                <span style={muted}>{t("金额 ≤")}</span>
                <input value={amax} onChange={(e) => { setAmax(e.target.value); setSim(null); }} inputMode="decimal" placeholder={t("不限")} aria-label={t("金额上限")} style={input} />
              </div>
              <div style={{ ...muted, padding: "8px 0 4px" }}>{t("单子类型")}</div>
              <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>{opt.kinds.map((k) => chip(kinds.includes(k.key), t(k.name), () => toggle(kinds, k.key, setKinds), k.key))}</div>
              {!!opt.customer_classes.length && <>
                <div style={{ ...muted, padding: "8px 0 4px" }}>{t("客户类别")}</div>
                <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>{opt.customer_classes.map((c) => chip(cust.includes(c), td(c), () => toggle(cust, c, setCust), c))}</div>
              </>}
              {!!opt.product_classes.length && <>
                <div style={{ ...muted, padding: "8px 0 4px" }}>{t("产品类别")}</div>
                <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>{opt.product_classes.map((c) => chip(prod.includes(c), td(c), () => toggle(prod, c, setProd), c))}</div>
              </>}
              {!!opt.depts.length && <>
                <div style={{ ...muted, padding: "8px 0 4px" }}>{t("发起人所在部门（含下级部门）")}</div>
                <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>{opt.depts.map((d) => chip(dept.includes(d.dept_id), td(d.name), () => toggle(dept, d.dept_id, setDept), d.dept_id))}</div>
              </>}
              {lab("规则名（可不填）")}
              <input value={name} onChange={(e) => setName(e.target.value)} maxLength={80} placeholder={t("比如：大单要财务和法务会签")} aria-label={t("规则名")} style={{ ...input, width: "min(320px, 100%)" }} />
              <div style={{ display: "flex", gap: 8, paddingTop: 12, flexWrap: "wrap" }}>
                {btn("试算", () => void trial(), false, !who.length)}
                {btn("保存", () => void save(), true, !who.length)}
                {btn("取消", () => { reset(); setAdding(false); })}
              </div>
              {sim && (
                <div data-rule-sim style={{ marginTop: 10, fontSize: 12.5, color: T.body }}>
                  <div>{tf("近 {x} 天 {y} 张审批单里，审批路线会变的 {z} 张、终审人会变的 {w} 张。", {
                    x: String(sim.window_days), y: String(sim.approvals_total), z: String(sim.approvals_changed_n), w: String(sim.final_changed_n) })}</div>
                  {(sim.approvals_changed || []).slice(0, 5).map((c: any) => (
                    <div key={c.ticket_id} style={{ ...muted, marginTop: 3 }}>
                      #{c.ticket_id} · {(c.before || []).map((x: string) => td(x)).join(" → ")} ⇒ {(c.after || []).map((x: string) => td(x)).join(" → ")}
                    </div>
                  ))}
                  {(sim.notes || []).map((n: string, i: number) => <div key={i} style={{ ...muted, marginTop: 3 }}>{td(n)}</div>)}
                </div>
              )}
            </div>
          )}
        </>)}
    </Section>
  );
}
