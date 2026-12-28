// 「业务全景 › 信息不一致」。后端 poc_pharma/bizview_conflicts_api.py（shared/bizview_conflicts / bizview_actions /
// bizview_trust）。挂载点：C1 的「业务全景」页里放 <BizConflicts demo={demo} notify={notify} />（自成一组卡片：待处理 /
// 已处理 / 周报汇总 / 来源可信度）。规矩：各来源原话 / 时间 / 出处 / 处理状态都摆出来；以哪个为准 → 先出确认卡、点确认
// 才记一条「人工确认」；涉及钱 / 合同 / 承诺的只有老板或经理能点确认（后端再验身份·withReauth 统一弹）；外来说法标「外
// 部信息 · 只当信号」；读接口失败三态：404 = 需要升级服务端 / 其它 = LoadFail / 读到才显示——业务全景没打开时如实说，绝
// 不显示成「没有不一致」。
import { useCallback, useEffect, useState } from "react";
import { apiRequest as req, withReauth } from "./api";
import { colon, t, td, tDemo, useLang, tn } from "./i18n";
import { uiConfirm } from "./confirm";
import { copyText } from "./copyText";
import { LoadFail, loadErrMsg } from "./panelState";
import { QsBtn, QsCard, QsPill, QsRow, QsSkelRow } from "./SysUI";

type Claim = { source: string; source_label: string; value: string; day: string; external: boolean };
type Card = { id: string; title: string; lines: string[]; needs: string };
type Item = {
  id: number; status: string; status_label: string; entity_label: string; field_label: string; verdict: string;
  level: string; risk: string; reason: string; claims: Claim[]; authority?: string[]; can_confirm?: boolean;
  read_only?: boolean;   // D2-1：自己负责客户的、牵涉钱的不一致——只能看，处理 / 确认仍由老板或经理
  card?: Card | null; customer_draft?: string; history?: { at: string; what: string }[];
  resolution?: { source_label?: string; value?: string; note?: string } | null;
};
type Tab = "open" | "done" | "digest" | "trust";
type Load = "loading" | "ok" | "old" | "err";

const LIVE = ["open", "asked"];
const TABS: Array<[Tab, string]> = [["open", "待处理"], ["done", "已处理"], ["digest", "周报汇总"], ["trust", "来源可信度"]];

export const bizConflictsApi = {
  list: (box: string) => req(`/api/dashboard/bizview/conflicts?box=${encodeURIComponent(box)}`),
  propose: (id: number, b: { choice: string; source?: string; value?: string; note?: string }) =>
    req(`/api/dashboard/bizview/conflicts/${Number(id)}/propose`, { method: "POST", body: b }),
  confirm: (id: number, card_id: string) =>
    withReauth(() => req(`/api/dashboard/bizview/conflicts/${Number(id)}/confirm`, { method: "POST", body: { card_id } })),
  cancel: (id: number) => req(`/api/dashboard/bizview/conflicts/${Number(id)}/cancel`, { method: "POST", body: {} }),
  dismiss: (id: number, note: string) =>
    withReauth(() => req(`/api/dashboard/bizview/conflicts/${Number(id)}/dismiss`, { method: "POST", body: { note } })),
  digest: (days: number) => req(`/api/dashboard/bizview/conflicts-digest?days=${Number(days)}`),
  trust: () => req("/api/dashboard/bizview/trust"),
  trustAccept: (id: number) =>
    withReauth(() => req(`/api/dashboard/bizview/trust/suggestions/${Number(id)}/accept`, { method: "POST", body: {} })),
  trustDecline: (id: number) => req(`/api/dashboard/bizview/trust/suggestions/${Number(id)}/decline`, { method: "POST", body: {} }),
};

const DEMO: Item[] = [{
  id: 1, status: "asked", status_label: "已问负责人", entity_label: "滨江改造项目", field_label: "状态", verdict: "conflict",
  level: "important", risk: "low", reason: "同一步骤「验收」两种说法", can_confirm: true, card: null,
  claims: [{ source: "erp:kingdee", source_label: "进销存 / 财务（金蝶）", value: "已验收", day: "11-03", external: false },
    { source: "chat:wecom", source_label: "聊天（企业微信）", value: "还没验收", day: "11-10", external: true }],
  history: [{ at: "", what: "发现不一致" }, { at: "", what: "已问1位负责人" }],
}];

export default function BizConflicts({ demo, notify }: { demo?: boolean; notify: (m: string) => void }) {
  useLang();
  const [tab, setTab] = useState<Tab>("open");
  const [ls, setLs] = useState<Load>(demo ? "ok" : "loading");
  const [err, setErr] = useState("");
  const [d, setD] = useState<any>(null);
  const [days, setDays] = useState(7);
  const [openId, setOpenId] = useState<number | null>(null);
  const [busy, setBusy] = useState(false);
  const [val, setVal] = useState("");
  const load = useCallback(async () => {
    if (demo) {
      setD(tab === "trust" ? { enabled: true, stats: [], suggestions: [], hints_on: true }
        : tab === "digest" ? { enabled: true, days, important: { total: 1, open: 1, done: 0 }, normal_count: 0, normal: [], pending: 0, flow_chases: 0 }
        : { enabled: true, items: tab === "open" ? DEMO : [] });
      setLs("ok"); return;
    }
    setLs("loading");
    try {
      setD(tab === "trust" ? await bizConflictsApi.trust() : tab === "digest" ? await bizConflictsApi.digest(days) : await bizConflictsApi.list(tab));
      setLs("ok");
    } catch (e: any) { setD(null); setLs(e?.status === 404 ? "old" : "err"); setErr(loadErrMsg(e)); }
  }, [demo, tab, days]);
  useEffect(() => { void load(); }, [load]);

  const act = async (fn: () => Promise<any>, ok?: string) => {
    if (demo) { notify(t("演示模式下不会真的执行")); return; }
    if (busy) return;
    setBusy(true);
    try { await fn(); if (ok) notify(t(ok)); setVal(""); await load(); }
    catch (e: any) { if (!e?.cancelled) notify(td(String(e?.detail || "")) || t("操作没成功，请稍后再试")); }
    finally { setBusy(false); }
  };

  const tabs = (
    <span style={{ display: "inline-flex", gap: 6, flexWrap: "wrap" }}>
      {TABS.map(([k, label]) => <QsBtn key={k} sm kind={tab === k ? "pri" : undefined} onClick={() => { setTab(k); setOpenId(null); }}>{t(label)}</QsBtn>)}
    </span>);

  const body = () => {
    if (ls === "loading") return [0, 1].map((i) => <QsSkelRow key={i} i={i} />);
    if (ls === "old") return <div className="qs-note">{t("需要升级服务端后才能使用信息不一致识别")}</div>;
    if (ls === "err") return <LoadFail msg={err} onRetry={() => void load()} color="var(--qs-warn)" />;
    if (!d?.enabled) return <div className="qs-note">{t("业务全景没有打开（或还没就绪），信息不一致识别暂不可用")}</div>;
    if (tab === "digest") return <Digest d={d} days={days} setDays={setDays} />;
    if (tab === "trust") return <Trust d={d} busy={busy} act={act} />;
    const items: Item[] = demo ? tDemo(d.items || []) : d.items || [];   // E5-3：演示数据跟界面语言（真实数据原样）
    if (!items.length) return <div className="qs-note">{tab === "open" ? t("现在没有要处理的不一致。系统只比对已经进到业务全景的数据——还没有接入数据来源时，这里会一直是空的。") : t("还没有处理过的不一致。")}</div>;
    return items.map((it, i) => (
      <div key={it.id}>
        <QsRow i={i} first={i === 0} onClick={() => setOpenId(openId === it.id ? null : it.id)}
          title={`${it.entity_label} · ${td(it.field_label)}`}
          tag={<>{" "}<QsPill tone={it.level === "important" ? "bad" : "off"}>{it.level === "important" ? t("重要") : t("一般")}</QsPill>
            {it.risk === "high" ? <>{" "}<QsPill tone="acc">{t("涉及钱 / 合同 / 承诺")}</QsPill></> : null}
            {it.verdict === "pending" ? <>{" "}<QsPill tone="wait">{t("待确认")}</QsPill></> : null}</>}
          desc={it.claims.map((c) => `${td(c.source_label)}${c.day ? ` ${c.day}` : ""}${colon()}${c.value}`).join(" ｜ ")}
          why={`${td(it.status_label)}${it.reason ? ` · ${td(it.reason)}` : ""}`} />
        {openId === it.id && <Detail it={it} busy={busy} act={act} val={val} setVal={setVal} notify={notify} />}
      </div>));
  };

  return (
    <QsCard title={t("信息不一致")} sub={t("各来源对同一件事说法不同时列在这里；重要的已自动问负责人，涉及钱和对外承诺的由老板或经理确认")} action={tabs}>
      {body()}
    </QsCard>);
}

function Detail({ it, busy, act, val, setVal, notify }: {
  it: Item; busy: boolean; act: (fn: () => Promise<any>, ok?: string) => Promise<void>; val: string; setVal: (v: string) => void;
  notify: (m: string) => void;
}) {
  const live = LIVE.includes(it.status) && !it.read_only;
  const card = it.card || null;
  return (
    <div style={{ margin: "4px 0 14px", padding: 14, border: "1px solid var(--qs-line2)", borderRadius: 20, background: "#fff", display: "grid", gap: 10 }}>
      {it.claims.map((c) => (
        <div key={c.source} style={{ display: "flex", gap: 10, alignItems: "center", flexWrap: "wrap", fontSize: 13.5 }}>
          <b style={{ minWidth: 120 }}>{td(c.source_label)}</b>
          <span style={{ color: "var(--qs-ink3)" }}>{c.day}</span>
          <span style={{ flex: "1 1 200px" }}>「{c.value}」</span>
          {c.external ? <QsPill tone="wait">{t("外部信息 · 只当信号")}</QsPill> : null}
          {live && !card ? <QsBtn sm disabled={busy} onClick={() => act(() => bizConflictsApi.propose(it.id, { choice: "source", source: c.source }))}>{t("以这个为准")}</QsBtn> : null}
        </div>))}
      {it.authority && it.authority.length ? <div className="qs-note">{t("这一项平时以谁为准")}{colon()}{it.authority.map((a) => td(a)).join(" > ")}</div> : null}
      {it.read_only ? <div className="qs-note">{t("这是你负责的客户，牵涉金额的不一致你可以看；以哪个为准由老板或经理确认。")}</div> : null}
      {live && !card && (
        <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
          <input className="qs-input" style={{ flex: "1 1 220px" }} maxLength={300} value={val} placeholder={t("都不对？写下实际情况，例如：已交付，未验收")}
            onChange={(e) => setVal(e.target.value)} />
          <QsBtn sm disabled={busy || !val.trim()} onClick={() => act(() => bizConflictsApi.propose(it.id, { choice: "value", value: val }))}>{t("按这个记")}</QsBtn>
          <QsBtn sm disabled={busy || !it.can_confirm} onClick={async () => {
            if (await uiConfirm(t("这几种说法不是一回事（或不用处理）？这条会结案，什么都不改。"))) await act(() => bizConflictsApi.dismiss(it.id, ""), "已结案");
          }}>{t("不是一回事")}</QsBtn>
        </div>)}
      {card && (
        <div role="group" aria-label={td(card.title)} style={{ border: "1px solid var(--qs-line2)", borderRadius: 12, padding: 12, display: "grid", gap: 6 }}>
          <b style={{ fontSize: 14 }}>{t("确认卡")} · {card.title}</b>
          {card.lines.map((ln, i) => <div key={i} style={{ fontSize: 13, color: "var(--qs-ink2)" }}>{td(ln)}</div>)}
          <div style={{ display: "flex", gap: 8, marginTop: 4 }}>
            {it.can_confirm ? <QsBtn kind="pri" sm disabled={busy} onClick={() => act(() => bizConflictsApi.confirm(it.id, card.id), "已确认")}>{t("确认")}</QsBtn>
              : <span className="qs-note">{t("已请老板或经理确认")}</span>}
            <QsBtn sm disabled={busy} onClick={() => act(() => bizConflictsApi.cancel(it.id))}>{t("撤回")}</QsBtn>
          </div>
        </div>)}
      {it.customer_draft ? (
        <div style={{ display: "grid", gap: 6 }}>
          <div className="qs-note">{t("请客户确认的草稿（需要你经现有渠道发给客户，系统不会自动发）")}</div>
          <div style={{ fontSize: 13.5, padding: 10, borderRadius: 12, background: "var(--qs-bg2, #f6f5f9)" }}>{it.customer_draft}</div>
          <span><QsBtn sm onClick={async () => {
            notify((await copyText(it.customer_draft || "")) ? t("已复制") : t("复制没成功，请手动选中复制"));
          }}>{t("复制")}</QsBtn></span>
        </div>) : null}
      {it.resolution ? <div className="qs-note">{t("处理结果")}{colon()}{it.resolution.source_label ? `${td(it.resolution.source_label)} · ` : ""}{it.resolution.value || t("不是一回事，已结案")}{it.resolution.note ? ` · ${it.resolution.note}` : ""}</div> : null}
      {it.history && it.history.length ? <div style={{ fontSize: 12.5, color: "var(--qs-ink3)" }}>{it.history.map((h) => td(h.what)).join(" → ")}</div> : null}
    </div>);
}

function Digest({ d, days, setDays }: { d: any; days: number; setDays: (n: number) => void }) {
  const imp = d.important || { total: 0, open: 0, done: 0 };
  return (
    <div style={{ display: "grid", gap: 10 }}>
      <span style={{ display: "inline-flex", gap: 6 }}>
        {[7, 30].map((n) => <QsBtn key={n} sm kind={days === n ? "pri" : undefined} onClick={() => setDays(n)}>{n === 7 ? t("近 7 天") : t("近 30 天")}</QsBtn>)}
      </span>
      <div style={{ fontSize: 13.5, display: "grid", gap: 4 }}>
        <div>{t("重要")}{colon()}{imp.total}（{t("已处理")} {imp.done} · {t("待处理")} {imp.open}）</div>
        <div>{t("一般（只记录，不打扰人）")}{colon()}{d.normal_count ?? 0}</div>
        <div>{t("待确认（系统拿不准）")}{colon()}{d.pending ?? 0}</div>
        <div>{t("自动追凭证")}{colon()}{d.flow_chases ?? 0}</div>
      </div>
      {(d.normal || []).length ? (d.normal as any[]).map((n, i) => (
        <QsRow key={n.id} i={i} first={i === 0} title={`${n.entity_label} · ${td(n.field_label)}`}
          desc={(n.sources || []).map((s: string) => td(s)).join(" / ")} why={td(n.status_label)} />))
        : <div className="qs-note">{t("这段时间没有一般级别的不一致。")}</div>}
    </div>);
}

function Trust({ d, busy, act }: { d: any; busy: boolean; act: (fn: () => Promise<any>, ok?: string) => Promise<void> }) {
  const sugs: any[] = d.suggestions || [];
  const stats: any[] = d.stats || [];
  return (
    <div style={{ display: "grid", gap: 12 }}>
      {!d.hints_on && <div className="qs-note">{t("来源可信度建议已关闭（可在「员工与权限」→「权限开关」里打开）")}</div>}
      {sugs.length ? sugs.map((s) => (
        <div key={s.id} style={{ border: "1px solid var(--qs-line2)", borderRadius: 12, padding: 12, display: "grid", gap: 8 }}>
          <div style={{ fontSize: 13.5 }}>{td(s.text)}</div>
          {s.status === "accepted" ? <QsPill tone="ok">{t("已定成公司规矩")}</QsPill>
            : d.can_accept ? <span style={{ display: "inline-flex", gap: 8 }}>
              <QsBtn kind="pri" sm disabled={busy} onClick={async () => {
                if (await uiConfirm(t("把这条定成公司规矩？以后同类不一致按它处理，可以随时再改。"))) await act(() => bizConflictsApi.trustAccept(s.id), "已定成公司规矩");
              }}>{t("以后按这个来")}</QsBtn>
              <QsBtn sm disabled={busy} onClick={() => act(() => bizConflictsApi.trustDecline(s.id), "90 天内不再提这条")}>{t("先不用")}</QsBtn>
            </span> : <span className="qs-note">{t("等老板决定")}</span>}
        </div>)) : <div className="qs-note">{t("还没有建议：拍板的次数够了才会提，AI 不会自己改规矩。")}</div>}
      {stats.length ? (
        <div style={{ display: "grid", gap: 4, fontSize: 13 }}>
          {stats.map((x, i) => (
            <div key={i} style={{ display: "flex", gap: 10, flexWrap: "wrap" }}>
              <b style={{ minWidth: 80 }}>{td(x.field_label)}</b><span style={{ minWidth: 120 }}>{td(x.source_label)}</span>
              <span>{t("对")} {x.right} · {t("错")} {x.wrong}</span>
              <span>{x.accuracy == null ? "—" : `${Math.round(x.accuracy * 100)}%`}</span>
              {x.lag_days != null ? <span>{t("平均晚更新")} {tn(x.lag_days, "天")}</span> : null}
            </div>))}
        </div>) : null}
    </div>);
}
