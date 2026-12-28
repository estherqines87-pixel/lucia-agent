// 隔离与演练 ›「以某人的视角看」（只老板·只读）。选一个员工：看他侧栏能看到哪些页面、能让 AI 做哪些事、额度多少、他发起
// 的审批谁来批、能看哪些数据。不登录成他、不显示他的聊天原文和个人指令内容——全部是后端按真实规则现算的。
import { useCallback, useEffect, useState } from "react";
import { t, td, useLang } from "./i18n";
import { iso } from "./isolationApi";
import { LoadFail, loadErrMsg } from "./panelState";
import { QsCard, QsDot, QsPill, QsRow, QsSkelRow } from "./SysUI";

const ROLE_CN: Record<string, string> = { boss: "老板", manager: "经理", sales: "销售", ops: "运营", default: "只读" };
const CAP: Record<string, [string, "ok" | "acc" | "off"]> = { all: ["能用", "ok"], partial: ["部分能用", "acc"], none: ["不能用", "off"] };
const sel = { height: 32, borderRadius: 8, border: "1px solid #d9d5e3", background: "#fff", padding: "0 8px", fontFamily: "inherit", fontSize: 13 } as const;

export default function ViewAsPanel({ demo }: { demo?: boolean }) {
  useLang();
  const [users, setUsers] = useState<any[]>([]);
  const [uid, setUid] = useState<number | null>(null);
  const [d, setD] = useState<any>(null);
  const [ls, setLs] = useState<"loading" | "ok" | "old" | "err">(demo ? "ok" : "loading");
  const [err, setErr] = useState("");
  const [vs, setVs] = useState<"idle" | "loading" | "ok" | "err">("idle");
  const load = useCallback(async () => {
    if (demo) { setUsers([]); setLs("ok"); return; }
    try { const r = await iso.viewAsUsers(); setUsers((r?.users || []).filter((u: any) => u.role !== "boss")); setLs("ok"); }
    catch (e: any) { setLs(e?.status === 404 ? "old" : "err"); setErr(loadErrMsg(e)); }
  }, [demo]);
  useEffect(() => { load(); }, [load]);
  const pick = async (id: number) => {
    setUid(id); setD(null); setVs("loading");
    try { setD(await iso.viewAs(id)); setVs("ok"); } catch (e: any) { setErr(loadErrMsg(e)); setVs("err"); }
  };
  const u = d?.user;
  return (<>
    <QsCard title={t("以某人的视角看")} sub={t("只读：不登录成他，不显示他的聊天原文")}>
      {ls === "loading" ? <QsSkelRow i={0} />
        : ls === "old" ? <div className="qs-note">{t("需要升级服务端后才能使用这个功能")}</div>
        : ls === "err" ? <LoadFail msg={err} onRetry={() => { setLs("loading"); void load(); }} color="var(--qs-warn)" />
        : !users.length ? <div className="qs-note">{t("公司里还没有老板以外的成员。")}</div>
        : <select style={sel} value={uid ?? ""} onChange={(e) => e.target.value && pick(Number(e.target.value))} aria-label={t("选一个人")}>
          <option value="">{t("选一个人")}</option>
          {users.map((x) => <option key={x.user_id} value={x.user_id}>{`${x.name || `#${x.user_id}`} · ${t(ROLE_CN[x.role] || "只读")}`}</option>)}
        </select>}
      {vs === "loading" && <QsSkelRow i={1} />}
      {vs === "err" && uid != null && <LoadFail msg={err} onRetry={() => pick(uid)} color="var(--qs-warn)" />}
    </QsCard>
    {vs === "ok" && u && <>
      <QsCard title={u.name || `#${u.user_id}`} sub={`${t(ROLE_CN[u.role] || "只读")}${u.supervisor ? ` · ${t("上级")} ${td(u.supervisor)}` : ""}${u.team_size ? ` · ${t("下属")} ${u.team_size}` : ""}`}>
        {(d.notes || []).map((n: string, i: number) => <div key={i} className="qs-note">{td(n)}</div>)}
        <div className="qs-note">{[u.feishu_bound ? t("已绑飞书") : t("没绑飞书"), u.wecom_bound ? t("已绑企业微信") : t("没绑企业微信"),
          u.has_personal_instructions ? t("设了个人指令") : t("没设个人指令")].join(" · ")}</div>
        {(d.data || []).map((x: string, i: number) => <QsRow key={`d${i}`} i={i} first={i === 0} lead={<QsDot state="na" />} title={td(x)} />)}
      </QsCard>
      <QsCard title={t("能看到的页面")}>
        <div style={{ display: "flex", flexWrap: "wrap", gap: 6 }}>
          {(d.pages || []).map((p: any) => <span key={p.page} title={p.note ? td(p.note) : undefined}><QsPill tone={p.visible ? "ok" : "off"}>{t(p.page)}</QsPill></span>)}
        </div>
      </QsCard>
      <QsCard title={t("能让 AI 做的事")}>
        {(d.capabilities || []).map((c: any, i: number) => {
          const s = CAP[c.state] || CAP.none;
          return <QsRow key={c.group} i={i} first={i === 0} lead={<QsDot state={c.state === "all" ? "ok" : c.state === "partial" ? "wait" : "off"} />}
            title={t(c.name)} desc={td(c.desc)} right={<QsPill tone={s[1]}>{t(s[0])}</QsPill>} />;
        })}
      </QsCard>
      <QsCard title={t("额度与审批")}>
        {(d.quotas || []).map((q: any, i: number) => (
          <QsRow key={q.item} i={i} first={i === 0} lead={<QsDot state={q.limit != null || q.unlimited ? "ok" : "na"} />} title={t(q.name)}
            desc={td(q.desc)} right={<span style={{ fontSize: 13 }}>{q.unlimited ? t("不限") : q.limit == null ? "—" : `${q.limit}${q.unit === "pct" ? "%" : ""}`}</span>} />
        ))}
        <QsRow i={9} lead={<QsDot state="wait" />} title={t("他发起的审批谁来批")} desc={(d.approval_route || []).map((x: string) => td(x)).join(" → ")} />
      </QsCard>
    </>}
  </>);
}
