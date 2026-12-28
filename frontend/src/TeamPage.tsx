// 我的团队（组织架构）——只给有下属的人（GET team/me 的 has_team）。只看工作元数据：用了几次 AI 办事、活跃天数、拦截与合
// 规提醒、发起了几张审批；**看不到任何人和 AI 的聊天原文**（页面上明说）。数据全来自 GET team/overview（后端只读
// audit_log）；不在你团队里的人（平级 / 别的部门 / 上级 / 老板）后端一律 404。活跃度要老板打开「员工活跃度记录」才有，
// 没开就照后端的话如实写。旧后端 404 → 提示升级服务端。
import { useCallback, useEffect, useState } from "react";
import { api } from "./api";
import { t, td, useLang, tn } from "./i18n";
import { LoadFail, loadErrMsg } from "./panelState";   // 读不到如实说 + 重试（原来当成「名下还没有团队成员」）
import SegSlide from "./SegSlide";
import { QsCard, QsPill, QsRow, QsSkelRow, QsStat } from "./SysUI";

const SEV_TONE: Record<string, "bad" | "acc" | "off"> = { high: "bad", medium: "acc", low: "off" };
const DEMO = {
  has_team: true, window_days: 7, activity_enabled: true, note: "只看工作记录（用了哪些 AI 能力、次数、拦截与审批），看不到任何人和 AI 的聊天原文。",
  members: [
    { user_id: 4, name: "Chloe Ward", title: "销售", dept: "销售部 / 华东组", risk_total: 1, max_severity: "medium", activity_count: 23, active_days: 5,
      approvals_submitted: 2, risk: [{ category: "合规触碰", count: 1, severity: "medium", last_seen: "11-11 15:20" }] },
    { user_id: 6, name: "Owen Hughes", title: "销售", dept: "销售部 / 华东组", risk_total: 0, max_severity: "low", activity_count: 9, active_days: 3,
      approvals_submitted: 0, risk: [] },
  ],
};

export default function TeamPage({ demo, narrow }: { demo?: boolean; narrow?: boolean }) {
  useLang();
  const [days, setDays] = useState<"7" | "30">("7");
  const [data, setData] = useState<any>(demo ? DEMO : null);
  const [outdated, setOutdated] = useState(false);
  const [open, setOpen] = useState<number | null>(null);
  const [fail, setFail] = useState<string | null>(null);

  const load = useCallback(async () => {
    if (demo) { setData(DEMO); return; }
    try { setData(await api.teamOverview(Number(days))); setFail(null); }
    catch (e: any) { if (e?.status === 404) setOutdated(true); else setFail(loadErrMsg(e)); setData({ members: [] }); }
  }, [demo, days]);
  useEffect(() => { setData(null); setFail(null); load(); }, [load]);

  const members: any[] = data?.members || [];
  const total = (k: string) => members.reduce((n, m) => n + (Number(m?.[k]) || 0), 0);

  return (
    <div className={`qs qs-page${narrow ? " qs-one" : ""}`}>
      <section className="qs-hero qs-in" aria-label={t("我的团队")}>
        <div className="qs-hero-main">
          <div style={{ minWidth: 0 }}>
            <div className="qs-hero-tt">{t("我的团队")}</div>
            <div className="qs-hero-sub">{t("只看工作记录（用了哪些 AI 能力、次数、拦截与审批），看不到任何人和 AI 的聊天原文。")}</div>
          </div>
        </div>
        <div className="qs-hero-side">
          <SegSlide size="sm" value={days} options={[["7", t("近 7 天")], ["30", t("近 30 天")]]} onChange={setDays} label={t("时间范围")} />
        </div>
      </section>
      {outdated ? <QsCard><div className="qs-note">{t("需要升级服务端后才能使用我的团队")}</div></QsCard>
        : fail !== null ? <QsCard><LoadFail msg={fail} onRetry={() => { setData(null); setFail(null); void load(); }} color="var(--qs-warn)" /></QsCard> : (
        <>
          <QsCard title={t("团队概况")} sub={data ? `${tn(members.length, "人")}` : ""}>
            <div style={{ display: "grid", gridTemplateColumns: narrow ? "repeat(2, minmax(0, 1fr))" : "repeat(4, minmax(0, 1fr))", gap: 10, padding: "4px 0 6px" }}>
              <QsStat value={total("activity_count")} label={t("用 AI 办事次数")} />
              <QsStat value={total("approvals_submitted")} label={t("发起审批")} />
              <QsStat value={total("risk_total")} label={t("拦截与合规提醒")} tone={total("risk_total") ? "bad" : ""} />
              <QsStat value={members.length} label={t("团队人数")} />
            </div>
            {data?.activity_note && <div className="qs-note">{td(String(data.activity_note))}</div>}
          </QsCard>
          <QsCard title={t("成员")} sub={t("点一行看拦截明细（只有类别与次数）")}>
            {data == null ? [0, 1, 2].map((i) => <QsSkelRow key={i} i={i} />)
              : !members.length ? <div className="qs-note" style={{ padding: "14px 0" }}>{t("你名下还没有团队成员（组织架构里没有人把你设成上级）")}</div>
                : members.map((m, i) => (
                  <QsRow key={m.user_id} i={i} first={i === 0} onClick={() => setOpen(open === m.user_id ? null : m.user_id)}
                    lead={<span className="qs-ava" aria-hidden="true">{String(m.name || "?").slice(0, 1)}</span>}
                    title={td(String(m.name || ""))}
                    desc={[td(String(m.title || "")), td(String(m.dept || "")),
                      `${t("用 AI 办事")} ${tn(m.activity_count, "次")}`, `${t("活跃")} ${tn(m.active_days, "天")}`,
                      `${t("发起审批")} ${m.approvals_submitted}`].filter(Boolean).join(" · ")}
                    right={m.risk_total ? <QsPill tone={SEV_TONE[m.max_severity] || "off"}>{t("拦截与合规提醒")} {m.risk_total}</QsPill>
                      : <QsPill tone="ok">{t("正常")}</QsPill>}>
                    {open === m.user_id && (
                      <div style={{ padding: "6px 0 2px", fontSize: 13, color: "var(--qs-ink2)" }}>
                        {(m.risk || []).length ? (m.risk || []).map((r: any, j: number) => (
                          <div key={j}>{td(String(r.category || ""))} × {r.count}{r.last_seen ? ` · ${t("最近")} ${r.last_seen}` : ""}</div>
                        )) : <div>{t("这段时间没有拦截与合规提醒")}</div>}
                      </div>
                    )}
                  </QsRow>
                ))}
          </QsCard>
        </>
      )}
    </div>
  );
}
