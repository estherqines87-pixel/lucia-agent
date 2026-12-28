// 审批中心（组织架构）——只在本企业设了组织架构时出现在侧栏（GET team/me 的 org）。四组：待我审批（当前轮到我这一级）/
// 我发起的 / 我团队发起的（只读）/ 全部（老板）。详情里有逐级步骤时间线。按钮按后端回的 can 显示：中间各级 = 「同意并上
// 送」+「驳回」；能终审的 = 「批准」+「驳回」；只读组一个按钮都没有。批 / 驳 / 上送都要再验身（api.approvalsDecide 走
// withReauth）；带上 step（防点到已经过去的那一步）。对外发布单只能在内容中心预览里确认（这里不给「批准」）。旧后端（
// team/me 404）→ 提示升级服务端。多端刷新：5 秒探一次审批版本戳，变了才拉列表（与经营概览同一个端点）。「批准并在本对话
// 破例」（只在能终审时出现·破例只在这张单的来源对话、只对发起人本人有效·默认到当天 23:59·最长 24 小时·可选只用 1 次）；
// 代批人处理的单标「代批」；多两组：代批（DelegationPanel）/ 临时破例（清单与收回）。
import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "./api";
import { statusLabel, StepsTimeline } from "./ApprovalSheets";
import { uiConfirm, uiConfirmNote } from "./confirm";
import DelegationPanel from "./DelegationPanel";
import { t, td, tf, useLang } from "./i18n";
import { stripMoney, unitLabel } from "./money";   // E4-2 企业本币：额度单位的符号跟本币；输入里带的符号都剥掉
import { EXC_CAPS, EXC_QUOTA } from "./orgPhase4";
import { hm, person, splitKind, toDate } from "./listKit";
import { agentDisplay } from "./notifyFormat";
import { LoadFail, loadErrMsg } from "./panelState";   // 读不到如实说 + 重试（原来当成「暂无审批单」）
import SegSlide from "./SegSlide";
import { QsBtn, QsCard, QsPill, QsRow, QsSkelRow } from "./SysUI";

type Box = "mine" | "requested" | "team" | "all" | "deleg" | "exc";
const BOX_LABEL: Record<Box, string> = { mine: "待我审批", requested: "我发起的", team: "我团队发起的", all: "全部", deleg: "代批", exc: "临时破例" };
const BOX_NOTE: Record<Box, string> = {
  mine: "轮到你这一级的单：同意并上送交给上一级，最后由老板终审；也可以驳回。",
  requested: "你发起的审批单，能看到现在在谁那儿、每一级的结果。",
  team: "你团队里的人发起的单，只能看，不能批。",
  all: "全公司的审批单。老板任何时候都能直接批准或驳回（越级）。",
  deleg: "把审批交给别人一段时间；代批人只能批代批额度以内的，超了照常往上送。",
  exc: "在审批单上开的临时口径：只在那一个对话里、只对发起人本人有效，到点自动失效，开的人和老板能提前收回。",
};
const EXC_STATUS: Record<string, string> = { active: "生效中", expired: "已到期", revoked: "已收回", used_up: "已用完" };
const NO_EXC = new Set(["account", "content_pub", "price_page"]);
const DEMO: any[] = [
  { ticket: 52, status: "PENDING", agent: "sales", task: "给 Maple Retail 返点 8 个点", reason: "返点须经老板审批", requester: "Chloe Ward",
    created_at: new Date(Date.now() - 3600e3).toISOString(), route_mode: "chain", assignee: "Leo Parker", step: 1,
    can: { approve: false, forward: true, reject: true, step: 1 }, demo: true,
    steps: [{ step: 1, approver: "Leo Parker", decision: "pending" }, { step: 2, approver: "Ella Brooks", decision: "pending" },
      { step: 3, approver: "老板", boss_layer: true, decision: "pending" }] },
];
const noAct = { approve: false, forward: false, reject: false, step: null };

export default function ApprovalBoxes({ demo, isBoss, notify, narrow }: {
  demo?: boolean; isBoss?: boolean; notify: (m: string) => void; narrow?: boolean;
}) {
  useLang();
  const boxes: Box[] = isBoss ? ["mine", "requested", "all", "deleg", "exc"] : ["mine", "requested", "team", "deleg", "exc"];   // 老板的「团队」= 全部
  const [box, setBox] = useState<Box>("mine");
  const [items, setItems] = useState<any[] | null>(demo ? DEMO : null);
  const [outdated, setOutdated] = useState(false);
  const [open, setOpen] = useState<any>(null);
  const [busy, setBusy] = useState(false);
  const [exc, setExc] = useState<any>(null);   // 正在填「批准并在本对话破例」的那张单 + 表单
  const [fail, setFail] = useState<string | null>(null);
  const rev = useRef<number | null>(null);

  const load = useCallback(async (b: Box) => {
    if (demo) { setItems(b === "mine" ? DEMO : []); return; }
    if (b === "deleg") { setItems([]); return; }
    try {
      const r: any = b === "exc" ? await api.exceptionsList(0) : await api.approvalsBox(b, 1);
      setItems(Array.isArray(r?.items) ? r.items : []);
      setFail(null);
    } catch (e: any) {
      if (e?.status === 404) setOutdated(true);
      else setFail(loadErrMsg(e));
      setItems([]);
    }
  }, [demo]);

  useEffect(() => { setItems(null); setFail(null); setOpen(null); load(box); }, [box, load]);
  useEffect(() => {   // 旧后端没有 team/me（也就没有逐级审批）→ 提示升级
    if (demo) return;
    api.teamMe().catch((e: any) => { if (e?.status === 404) setOutdated(true); });
  }, [demo]);
  useEffect(() => {   // 多端刷新：版本戳变了才拉
    if (demo) return;
    const iv = window.setInterval(async () => {
      try {
        const r: any = await api.approvalsVersion();
        const v = Number(r?.rev ?? 0);
        if (rev.current !== null && v !== rev.current) load(box);
        rev.current = v;
      } catch { /* 静默 */ }
    }, 5000);
    return () => window.clearInterval(iv);
  }, [demo, box, load]);

  const openDetail = async (it: any) => {
    setOpen(it);
    if (demo || it?.demo) return;
    try { const r: any = await api.approvalDetail(Number(it.ticket)); if (r?.ticket) setOpen({ ...it, ...r }); } catch { /* 用列表数据 */ }
  };

  const act = async (it: any, action: "approve" | "forward" | "reject") => {
    if (busy) return;
    let note = "";
    if (action === "reject") {
      const v = await uiConfirmNote(`${t("驳回")} ${t("审批单")} #${it.ticket}？`, t("批注（可不填）：比如为什么驳回、怎么改再提"));
      if (v === null) return;
      note = v;
    }
    if (demo) { notify(t(action === "reject" ? "已驳回" : action === "forward" ? "已同意并上送" : "已批准")); return; }
    setBusy(true);
    try {
      const r: any = await api.approvalsDecide(Number(it.ticket), action, note, (it.can || {}).step ?? null);
      notify(r?.forwarded ? `${t("已同意，交给")} ${td(person(r.next)) || t("老板")} ${t("审批")}` : t(action === "reject" ? "已驳回" : "已批准"));
      await load(box);
      if (open && Number(open.ticket) === Number(it.ticket)) await openDetail(it);
    } catch (e: any) {
      if (e?.cancelled) return;                         // 再验身点了取消：单子没动，不报错
      notify(td(String(e?.detail || "")) || t("操作失败，请重试"));
      if (e?.status === 409 || e?.status === 404) {     // 这一步已被别人处理 / 单子不在了：按最新的重新显示
        await load(box);
        if (open && Number(open.ticket) === Number(it.ticket)) await openDetail(it);
      }
    } finally { setBusy(false); }
  };

  const canOf = (it: any) => it?.can || (isBoss && String(it?.status || "") === "PENDING" ? { approve: true, forward: false, reject: true, step: null } : noAct);
  const actions = (it: any) => {
    const can = canOf(it);
    if (String(it?.status || "") !== "PENDING" || it?.readonly) return null;
    const pub = String(it?.agent || "") === "content_pub";
    return (
      <span className="qs-ap-acts" onClick={(e) => e.stopPropagation()}>
        {can.reject && <QsBtn sm disabled={busy} onClick={() => act(it, "reject")}>{t("驳回")}</QsBtn>}
        {can.forward && <QsBtn sm kind="pri" disabled={busy} onClick={() => act(it, "forward")}>{t("同意并上送")}</QsBtn>}
        {can.approve && !pub && <QsBtn sm kind="pri" disabled={busy} onClick={() => act(it, "approve")}>{t("批准")}</QsBtn>}
        {can.approve && !NO_EXC.has(String(it?.agent || "")) && (
          <QsBtn sm disabled={busy} onClick={() => setExc({ ticket: it.ticket, step: can.step ?? null, kind: "quota", key: "discount_pct",
            value: "", until: "", once: false, reason: "" })}>{t("批准并在本对话破例")}</QsBtn>)}
      </span>
    );
  };

  // 「批准并在本对话破例」：先核破例再批（核不过整单不批）；只在这张单的来源对话、只对发起人本人有效
  const submitExc = async () => {
    if (!exc || busy) return;
    const spec: Record<string, any> = { kind: exc.kind, key: exc.key, reason: exc.reason || "" };
    if (exc.kind === "quota") {
      const v = Number(stripMoney(exc.value || "").replace(/%/g, ""));
      if (!Number.isFinite(v) || v <= 0) { notify(t("破例额度要填一个大于 0 的数")); return; }
      spec.value = v;
    }
    if (exc.until) spec.until = new Date(exc.until).toISOString();
    if (exc.once) spec.max_uses = 1;
    if (demo) { notify(t("已批准，并在这个对话里临时放宽")); setExc(null); return; }
    setBusy(true);
    try {
      const r: any = await api.approvalsDecide(Number(exc.ticket), "approve_exception", "", exc.step ?? null, spec);
      notify(r?.exception ? tf("已批准，临时口径：{x}，有效至{y}", { x: td(r.exception.label), y: td(r.exception.until) })
        : td(String(r?.exception_error || "")) || t("已批准"));
      setExc(null);
      await load(box);
    } catch (e: any) {
      if (!e?.cancelled) {
        notify(td(String(e?.detail || "")) || t("操作失败，请重试"));
        if (e?.status === 409 || e?.status === 404) { setExc(null); await load(box); }
      }
    } finally { setBusy(false); }
  };
  const excForm = () => exc && (
    <div className="qs-in" style={{ border: "1px solid rgba(0,0,0,.08)", borderRadius: 12, padding: "10px 12px", margin: "8px 0", display: "grid", gap: 8 }}
      onClick={(e) => e.stopPropagation()}>
      <div style={{ fontWeight: 600, fontSize: 13.5 }}>{tf("批准审批单 #{n}，并在这个对话里临时放宽", { n: exc.ticket })}</div>
      <div style={{ fontSize: 12.5, color: "var(--qs-ink3)" }}>{t("只在这张单的来源对话里、只对发起人本人有效；默认到今天 23:59，最长 24 小时；不能超过你自己此刻的权限或额度；过期后照常按规则办。")}</div>
      <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center", fontSize: 13 }}>
        <select value={exc.kind} aria-label={t("破例类型")} onChange={(e) => setExc({ ...exc, kind: e.target.value, key: e.target.value === "quota" ? "discount_pct" : "quote" })}>
          <option value="quota">{t("放宽一项额度")}</option><option value="capability">{t("临时开一项能力")}</option>
        </select>
        <select value={exc.key} aria-label={t("破例项目")} onChange={(e) => setExc({ ...exc, key: e.target.value })} style={{ maxWidth: "100%" }}>
          {(exc.kind === "quota" ? EXC_QUOTA.map(([k, n]) => [k, n]) : EXC_CAPS).map(([k, n]) => <option key={k} value={k}>{t(n)}</option>)}
        </select>
        {exc.kind === "quota" && (<>
          <span>≤</span>
          <input value={exc.value} inputMode="decimal" onChange={(e) => setExc({ ...exc, value: e.target.value })} style={{ width: 96 }} aria-label={t("临时额度")} />
          <span style={{ color: "var(--qs-ink3)" }}>{unitLabel(EXC_QUOTA.find(([k]) => k === exc.key)?.[2] || "")}</span>
        </>)}
      </div>
      <div style={{ display: "flex", gap: 10, flexWrap: "wrap", alignItems: "center", fontSize: 12.5 }}>
        <span>{t("有效至")}</span>
        <input type="datetime-local" value={exc.until} onChange={(e) => setExc({ ...exc, until: e.target.value })} aria-label={t("有效至")} />
        <span style={{ color: "var(--qs-ink3)" }}>{t("不填 = 今天 23:59")}</span>
        <label style={{ display: "inline-flex", gap: 6, alignItems: "center" }}>
          <input type="checkbox" checked={!!exc.once} onChange={(e) => setExc({ ...exc, once: e.target.checked })} />{t("只用 1 次")}
        </label>
      </div>
      <input value={exc.reason} placeholder={t("理由（可不填）")} aria-label={t("理由（可不填）")} onChange={(e) => setExc({ ...exc, reason: e.target.value })} style={{ fontSize: 12.5 }} />
      <div style={{ display: "flex", gap: 8 }}>
        <QsBtn sm kind="pri" disabled={busy} onClick={() => void submitExc()}>{t("批准并破例")}</QsBtn>
        <QsBtn sm disabled={busy} onClick={() => setExc(null)}>{t("取消")}</QsBtn>
      </div>
    </div>
  );

  const revokeExc = async (it: any) => {
    if (!(await uiConfirm(tf("收回临时破例 {x}？收回后这个对话马上恢复原来的规则。", { x: it.code })))) return;
    if (demo) { notify(t("已收回")); return; }
    setBusy(true);
    try { await api.exceptionRevoke(Number(it.id)); notify(t("已收回")); await load(box); }
    catch (e: any) {
      if (!e?.cancelled) {
        notify(td(String(e?.detail || "")) || t("操作失败，请重试"));
        if (e?.status === 409 || e?.status === 404) await load(box);
      }
    }
    finally { setBusy(false); }
  };
  const excRow = (it: any, i: number) => (
    <QsRow key={`e${it.id}`} i={i} first={i === 0}
      title={<span className="qs-ap-tt"><span className="qs-kind">{it.code}</span><span>{td(it.label)}</span></span>}
      desc={[tf("{x} 给 {y}", { x: td(it.granter), y: td(it.grantee) }), `#${it.ticket}`, it.until ? `${t("有效至")}${td(it.until)}` : "",
        it.max_uses ? tf("已用 {n}/{m} 次", { n: it.used, m: it.max_uses }) : tf("已用 {n} 次", { n: it.used })].filter(Boolean).join(" · ")}
      right={it.can_revoke ? <QsBtn sm disabled={busy} onClick={() => void revokeExc(it)}>{t("收回")}</QsBtn>
        : <QsPill tone={it.status === "active" ? "acc" : "off"}>{t(EXC_STATUS[it.status] || it.status)}</QsPill>} />
  );

  const list = items || [];
  const row = (it: any, i: number) => {
    const [label, tone] = statusLabel(it);
    const [kind, body] = splitKind(td(String(it.task || it.reason || "")));
    const where = it.route_mode === "chain" && String(it.status) === "PENDING" && it.assignee
      ? `${t("现在在")} ${it.assignee === "老板" ? t("老板") : td(person(it.assignee))} ${t("处")}` : "";
    const deleg = it?.can?.as_delegate ? t("代批") : "";
    return (
      <QsRow key={it.ticket} i={i} first={i === 0} onClick={() => openDetail(it)} go
        title={<span className="qs-ap-tt">{kind && <span className="qs-kind">{t(kind)}</span>}<span>{body}</span></span>}
        desc={[t(agentDisplay(String(it.agent || ""))), it.requester ? `${t("提交人")} ${td(person(it.requester))}` : "",
          where, deleg, hm(toDate(it.created_at)), `#${it.ticket}`].filter(Boolean).join(" · ")}
        right={actions(it) || <QsPill tone={tone}>{t(label)}</QsPill>} />
    );
  };

  return (
    <div className={`qs qs-page${narrow ? " qs-one" : ""}`}>
      <section className="qs-hero qs-in" aria-label={t("审批中心")}>
        <div className="qs-hero-main">
          <div style={{ minWidth: 0 }}>
            <div className="qs-hero-tt">{t("审批中心")}</div>
            <div className="qs-hero-sub">{t("单子先到直属上级，逐级往上送，最后由老板终审；批准后照旧自动续办、只执行一次。")}</div>
          </div>
        </div>
      </section>
      {outdated ? <QsCard><div className="qs-note">{t("需要升级服务端后才能使用审批中心")}</div></QsCard> : (
        <QsCard className="qs-ap-card" title={t(BOX_LABEL[box])} sub={t(BOX_NOTE[box])}
          action={<SegSlide size="sm" value={box} options={boxes.map((b): [Box, string] => [b, t(BOX_LABEL[b])])} onChange={setBox} label={t("审批分组")} />}>
          {open ? (
            <div className="qs-in" key={`d${open.ticket}`} style={{ padding: "6px 0" }}>
              <div style={{ display: "flex", gap: 8, alignItems: "center", marginBottom: 8 }}>
                <QsBtn sm onClick={() => setOpen(null)}>{t("返回列表")}</QsBtn>
                <span style={{ fontWeight: 600 }}>{t("审批单")} #{open.ticket}</span>
                <span style={{ marginLeft: "auto" }}>{actions(open)}</span>
              </div>
              <div style={{ fontSize: 14.5, lineHeight: 1.65, whiteSpace: "pre-wrap", wordBreak: "break-word" }}>{td(String(open.task || open.reason || ""))}</div>
              <div style={{ fontSize: 13, color: "var(--qs-ink3)", marginTop: 4 }}>{t("需审批原因")}：{td(String(open.reason || "—"))}</div>
              {exc && Number(exc.ticket) === Number(open.ticket) && excForm()}
              <StepsTimeline steps={open.steps} />
              {open.readonly && <div className="qs-note">{t("你团队里的人发起的单，只能看，不能批。")}</div>}
            </div>
          ) : box === "deleg" ? <DelegationPanel demo={demo} ping={notify} bare />
            : items == null ? [0, 1, 2].map((i) => <QsSkelRow key={i} i={i} />)
            : fail !== null ? <LoadFail msg={fail} onRetry={() => { setItems(null); setFail(null); void load(box); }} color="var(--qs-warn)" />
            : !list.length ? <div className="qs-note" style={{ padding: "14px 0" }}>{t(box === "mine" ? "现在没有轮到你审批的单" : box === "exc" ? "暂无临时破例" : "暂无审批单")}</div>
              : box === "exc" ? list.map(excRow) : (<>{exc && excForm()}{list.map(row)}</>)}
        </QsCard>
      )}
    </div>
  );
}
