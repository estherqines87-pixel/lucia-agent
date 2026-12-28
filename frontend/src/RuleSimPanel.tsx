// 隔离与演练 ›「规则试算」（只老板·只读）。改权限 / 额度 / 审批设置之前，先拿过去 30 天的单子按「现在」和「改完」各算一
// 遍：哪些单的审批人会变、谁用过的功能会被拦、哪些单会自动通过。后端用的就是真实判定函数（只是叠在副本上算）；这里不改
// 任何设置——真要改去「员工与权限」原有页面（照旧再验身）。
import { useCallback, useEffect, useState } from "react";
import { t, td, useLang, tn } from "./i18n";
import { iso } from "./isolationApi";
import { LoadFail, loadErrMsg } from "./panelState";
import { QsBtn, QsCard, QsDot, QsRow, QsSkelRow, QsStat } from "./SysUI";

type Opt = { roles: Array<{ key: string; name: string }>; users: Array<{ user_id: number; name: string; role: string }>;
  groups: Array<{ key: string; name: string }>; quota_items: Array<{ key: string; name: string; unit: string }>;
  settings: { route_mode: string; self_quota_autopass: boolean }; has_org: boolean };
type Change = { kind: string; subject?: string; item?: string; limit?: number | null; group?: string; allowed?: boolean | null; key?: string; value?: any };

const sel = { height: 32, borderRadius: 8, border: "1px solid #d9d5e3", background: "#fff", padding: "0 8px", fontFamily: "inherit", fontSize: 13 } as const;

export default function RuleSimPanel({ demo, notify }: { demo?: boolean; notify: (m: string) => void }) {
  useLang();
  const [opt, setOpt] = useState<Opt | null>(null);
  const [ls, setLs] = useState<"loading" | "ok" | "old" | "err">(demo ? "ok" : "loading");
  const [err, setErr] = useState("");
  const [kind, setKind] = useState("quota");
  const [subj, setSubj] = useState("role:sales");
  const [item, setItem] = useState("deal_amount");
  const [group, setGroup] = useState("quote");
  const [val, setVal] = useState("");
  const [allow, setAllow] = useState("deny");
  const [okey, setOkey] = useState("route_mode");
  const [oval, setOval] = useState("direct");
  const [list, setList] = useState<Change[]>([]);
  const [res, setRes] = useState<any>(null);
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    if (demo) {
      setOpt({ roles: [{ key: "manager", name: "经理" }, { key: "sales", name: "销售" }], users: [], groups: [{ key: "quote", name: "报价与产品资料" }],
        quota_items: [{ key: "deal_amount", name: "单笔成交金额", unit: "yuan" }], settings: { route_mode: "stepwise", self_quota_autopass: false }, has_org: true });
      setLs("ok"); return;
    }
    try { setOpt(await iso.ruleOptions()); setLs("ok"); } catch (e: any) { setLs(e?.status === 404 ? "old" : "err"); setErr(loadErrMsg(e)); }
  }, [demo]);
  useEffect(() => { load(); }, [load]);

  const subjName = (s?: string) => {
    if (!s || !opt) return "";
    const [k, v] = s.split(":");
    return k === "role" ? t(opt.roles.find((r) => r.key === v)?.name || v) : (opt.users.find((u) => String(u.user_id) === v)?.name || `#${v}`);
  };
  const describe = (c: Change): string => {
    if (c.kind === "quota") {
      const it = opt?.quota_items.find((x) => x.key === c.item);
      return `${subjName(c.subject)} · ${t(it?.name || "")} → ${c.limit == null ? t("不设额度") : `${c.limit}${it?.unit === "pct" ? "%" : ""}`}`;
    }
    if (c.kind === "capability") return `${subjName(c.subject)} · ${t(opt?.groups.find((g) => g.key === c.group)?.name || "")} → ${c.allowed == null ? t("跟随出厂") : c.allowed ? t("允许") : t("不允许")}`;
    return c.key === "route_mode" ? `${t("审批方式")} → ${c.value === "direct" ? t("直达能终审的人") : t("逐级审批")}` : `${t("额度内免审批")} → ${c.value ? t("打开") : t("关闭")}`;
  };
  const add = () => {
    let c: Change;
    if (kind === "quota") {
      const n = val.trim() === "" ? null : Number(val);
      if (n !== null && (!Number.isFinite(n) || n < 0)) { notify(t("请输入不小于 0 的数字，留空表示不设额度")); return; }
      c = { kind, subject: subj, item, limit: n };
    } else if (kind === "capability") c = { kind, subject: subj, group, allowed: allow === "inherit" ? null : allow === "allow" };
    else c = { kind, key: okey, value: okey === "route_mode" ? oval : oval === "on" };
    if (list.length >= 20) { notify(t("一次最多试 20 项改动")); return; }
    setList((l) => [...l, c]); setRes(null);
  };
  const run = async () => {
    if (!list.length || busy) return;
    if (demo) { notify(t("演示模式下不会真的执行")); return; }
    setBusy(true);
    try { setRes(await iso.ruleSimulate(list)); }
    catch (e: any) { notify(td(String(e?.detail || "")) || t("操作没成功，请稍后再试")); }
    finally { setBusy(false); }
  };
  const subjOptions = opt ? [...opt.roles.map((r) => [`role:${r.key}`, `${t("角色")}：${t(r.name)}`]), ...opt.users.map((u) => [`user:${u.user_id}`, `${t("个人")}：${u.name || `#${u.user_id}`}`])] : [];
  return (<>
    <QsCard title={t("规则试算")} sub={t("改之前先用过去 30 天的单子算一遍，看哪些单会变；这里不改任何设置")}>
      {ls === "loading" ? <QsSkelRow i={0} />
        : ls === "old" ? <div className="qs-note">{t("需要升级服务端后才能使用规则试算")}</div>
        : ls === "err" ? <LoadFail msg={err} onRetry={() => { setLs("loading"); void load(); }} color="var(--qs-warn)" />
        : opt && (<>
          {!opt.has_org && <div className="qs-note">{t("还没设组织架构：审批一律只老板批，改额度和审批设置不会改变谁来批。能力权限的试算照常可用。")}</div>}
          <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center", padding: "6px 0" }}>
            <select style={sel} value={kind} onChange={(e) => setKind(e.target.value)} aria-label={t("改什么")}>
              <option value="quota">{t("额度")}</option><option value="capability">{t("能力权限")}</option><option value="org_setting">{t("审批设置")}</option>
            </select>
            {kind !== "org_setting" && <select style={sel} value={subj} onChange={(e) => setSubj(e.target.value)} aria-label={t("给谁")}>
              {subjOptions.map(([k, l]) => <option key={k} value={k}>{l}</option>)}
            </select>}
            {kind === "quota" && <>
              <select style={sel} value={item} onChange={(e) => setItem(e.target.value)} aria-label={t("额度项")}>
                {opt.quota_items.map((q) => <option key={q.key} value={q.key}>{t(q.name)}</option>)}
              </select>
              <input style={{ ...sel, width: 140 }} value={val} onChange={(e) => setVal(e.target.value)} inputMode="decimal" placeholder={t("新额度（留空=不设）")} aria-label={t("新额度")} />
            </>}
            {kind === "capability" && <>
              <select style={sel} value={group} onChange={(e) => setGroup(e.target.value)} aria-label={t("能力")}>
                {opt.groups.map((g) => <option key={g.key} value={g.key}>{t(g.name)}</option>)}
              </select>
              <select style={sel} value={allow} onChange={(e) => setAllow(e.target.value)} aria-label={t("允许吗")}>
                <option value="deny">{t("不允许")}</option><option value="allow">{t("允许")}</option><option value="inherit">{t("跟随出厂")}</option>
              </select>
            </>}
            {kind === "org_setting" && <>
              <select style={sel} value={okey} onChange={(e) => { setOkey(e.target.value); setOval(e.target.value === "route_mode" ? "direct" : "on"); }} aria-label={t("设置项")}>
                <option value="route_mode">{t("审批方式")}</option><option value="self_quota_autopass">{t("额度内免审批")}</option>
              </select>
              <select style={sel} value={oval} onChange={(e) => setOval(e.target.value)} aria-label={t("改成")}>
                {okey === "route_mode" ? <><option value="direct">{t("直达能终审的人")}</option><option value="stepwise">{t("逐级审批")}</option></>
                  : <><option value="on">{t("打开")}</option><option value="off">{t("关闭")}</option></>}
              </select>
            </>}
            <QsBtn sm onClick={add}>{t("加入试算")}</QsBtn>
          </div>
          {list.map((c, i) => (
            <QsRow key={i} i={i} first={i === 0} lead={<QsDot state="wait" />} title={describe(c)}
              right={<QsBtn sm onClick={() => { setList((l) => l.filter((_, j) => j !== i)); setRes(null); }}>{t("移除")}</QsBtn>} />
          ))}
          <div style={{ paddingTop: 8 }}><QsBtn kind="pri" disabled={!list.length || busy} onClick={run}>{busy ? t("试算中…") : t("开始试算")}</QsBtn></div>
        </>)}
    </QsCard>
    {res && <QsCard title={t("试算结果")} sub={`${t("近")} ${tn(res.window_days, "天")} · ${res.approvals_total} ${t("张审批单")}`}>
      <div style={{ display: "grid", gridTemplateColumns: "repeat(3, minmax(0, 1fr))", gap: 10, padding: "4px 0 8px" }}>
        <QsStat value={res.approvals_changed_n} label={t("审批路线会变的单")} />
        <QsStat value={res.final_changed_n} label={t("终审人会变的单")} />
        <QsStat value={res.autopass_n} label={t("会自动通过的单")} />
      </div>
      {(res.notes || []).map((n: string, i: number) => <div key={i} className="qs-note">{td(n)}</div>)}
      {!res.approvals_changed?.length ? <div className="qs-note">{t("近 30 天的审批单都不受影响。")}</div>
        : res.approvals_changed.map((c: any, i: number) => (
          <QsRow key={c.ticket_id} i={i} first={i === 0} lead={<QsDot state={c.autopass_after ? "ok" : "wait"} />}
            title={`#${c.ticket_id} · ${t(c.agent)} · ${td(c.requester)}`}
            desc={`${t("现在")}：${c.before.map((x: string) => td(x)).join(" → ")}　${t("改完")}：${c.after.map((x: string) => td(x)).join(" → ")}`}
            why={c.autopass_after && !c.autopass_before ? t("改完后这张单的金额在发起人额度内，会自动通过") : undefined} />
        ))}
      {!!res.newly_blocked?.length && <>
        <div className="qs-sec"><b>{t("改完会被拦")}</b></div>
        {res.newly_blocked.map((x: any, i: number) => <QsRow key={`b${i}`} i={i} lead={<QsDot state="bad" />} title={`${td(x.user)} · ${t(x.group)}`} desc={`${t("近 30 天用过")} ${tn(x.times, "次")}`} />)}
      </>}
      {!!res.newly_allowed?.length && <>
        <div className="qs-sec"><b>{t("改完会放开")}</b></div>
        {res.newly_allowed.map((x: any, i: number) => <QsRow key={`a${i}`} i={i} lead={<QsDot state="ok" />} title={`${td(x.user)} · ${t(x.group)}`} desc={`${t("近 30 天被拦过")} ${tn(x.times, "次")}`} />)}
      </>}
    </QsCard>}
  </>);
}
