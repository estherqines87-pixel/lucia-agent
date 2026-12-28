// 手机版：网页入口 ?m=1，可「添加到主屏幕」（public/manifest.webmanifest）。只做三件手机上最常用的事：审批（含小应用审
// 批）、看经营数据、看通知。全部复用现有接口与登录 / 二次验证 / 再验身（审批批准走 api.approvalsDecide → withReauth；
// ReauthHost 在 main.tsx 根上，手机版同样弹验证框）。白色外观、单列、底部三个标签；读不到如实说（404＝需要升级服务端 /
// 其它＝LoadFail 重试），绝不显示成「没有数据」。
import { useCallback, useEffect, useState } from "react";
import { api, isLoggedIn, setAuthExpiredHandler, setToken } from "./api";
import { PayloadView, StepsTimeline } from "./ApprovalSheets";   // 手机上也能看审批单全文与明细
import AiWorklogPanel from "./AiWorklogPanel";   // C6-9 AI 工作日志（手机版也看得到·老板 / 经理）
import { bizApi } from "./bizApi";
import BizView from "./BizView";   // C1 业务全景（含 C2 信息不一致提醒·C12 数据工具）——手机版加「业务」页签
import { t, td, useLang } from "./i18n";
import { uiConfirm, uiConfirmNote } from "./confirm";
import { LoadFail, loadErrMsg } from "./panelState";
import { toNotifyView } from "./notifyFormat";
import { QsBtn, QsCard, QsPill, QsRow, QsSkelRow } from "./SysUI";

// 加「业务」= 业务全景（员工只看自己负责的客户·后端按角色过滤），信息不一致提醒在里面
type Tab = "approvals" | "data" | "biz" | "notify";
const TABS: Array<[Tab, string]> = [["approvals", "审批"], ["data", "数据"], ["biz", "业务"], ["notify", "通知"]];

// 手机版轻提示（业务全景等组件「已合并 / 已保存」这类结果用）——不用原生 alert（界面规矩）
function mNotify(m: string) {
  if (typeof document === "undefined" || !m) return;
  const el = document.createElement("div");
  el.textContent = m;
  el.setAttribute("role", "status");
  Object.assign(el.style, { position: "fixed", left: "50%", bottom: "84px", transform: "translateX(-50%)", maxWidth: "86vw",
    background: "rgba(30,28,40,.92)", color: "#fff", padding: "8px 14px", borderRadius: "10px", fontSize: "13.5px", zIndex: "50" });
  document.body.appendChild(el);
  window.setTimeout(() => el.remove(), 2600);
}

export default function MobileApp() {
  useLang();
  const [logged, setLogged] = useState(isLoggedIn());
  const [tab, setTab] = useState<Tab>("approvals");
  // 会话过期（任何接口回 401）→ 回登录页；原来没注册，过期后一直停在「载入中」
  useEffect(() => { setAuthExpiredHandler(() => setLogged(false)); }, []);
  if (!logged) return <MobileLogin onDone={() => setLogged(true)} />;
  return <MobileHome tab={tab} setTab={setTab} onOut={() => setLogged(false)} />;
}

/** 当前登录角色（手机版自己读一次 /api/auth/me）：读到才进三个标签；读不到给 LoadFail + 重试（原来 useMyRole 失败返回 "" → 永远载入中）。 */
function useRole(): { role: string; st: "loading" | "ok" | "err"; err: string; retry: () => void } {
  const [role, setRole] = useState("");
  const [st, setSt] = useState<"loading" | "ok" | "err">("loading");
  const [err, setErr] = useState("");
  const [gen, setGen] = useState(0);
  useEffect(() => {
    let alive = true;
    setSt("loading");
    api.me().then((r: any) => {
      if (!alive) return;
      const v = String(r?.role || "");
      if (v) { setRole(v); setSt("ok"); } else { setErr(t("读不到你的账号角色，请重试")); setSt("err"); }
    }).catch((e: any) => {
      if (!alive || e?.status === 401) return;   // 401 已由 setAuthExpiredHandler 送回登录页
      setErr(loadErrMsg(e)); setSt("err");
    });
    return () => { alive = false; };
  }, [gen]);
  return { role, st, err, retry: () => setGen((g) => g + 1) };
}

function MobileHome({ tab, setTab, onOut }: { tab: Tab; setTab: (t: Tab) => void; onOut: () => void }) {
  useLang();
  const me = useRole();
  return (
    <div className="qs" style={{ minHeight: "100dvh", background: "#f6f5f9", display: "flex", flexDirection: "column" }}>
      <header style={{ position: "sticky", top: 0, zIndex: 2, background: "#fff", borderBottom: "1px solid var(--qs-line)",
        padding: "calc(env(safe-area-inset-top) + 10px) 16px 10px", display: "flex", alignItems: "center", gap: 8 }}>
        <b style={{ fontSize: 17 }}>Lucia</b>
        <span style={{ flex: 1 }} />
        <a href="/" style={{ fontSize: 13, color: "var(--qs-ink2)" }}>{t("电脑版")}</a>
        <QsBtn sm onClick={async () => {
          if (!(await uiConfirm(t("退出登录？")))) return;
          try { await api.logout(); } catch { /* 会话已失效也照样退出 */ }
          setToken(""); onOut();
        }}>{t("退出")}</QsBtn>
      </header>
      <main style={{ flex: 1, padding: "12px 16px 90px", display: "grid", gap: 12, alignContent: "start" }}>
        {me.st === "loading" ? <QsCard>{[0, 1].map((i) => <QsSkelRow key={i} i={i} />)}</QsCard>
          : me.st === "err" ? <QsCard><LoadFail msg={me.err} onRetry={me.retry} /></QsCard>
          : tab === "approvals" ? <MApprovals role={me.role} />
          : tab === "data" ? <><MData role={me.role} />{(me.role === "boss" || me.role === "manager") && <AiWorklogPanel narrow />}</>
          : tab === "biz" ? <BizView narrow notify={mNotify} /> : <MNotify />}
      </main>
      <nav style={{ position: "fixed", left: 0, right: 0, bottom: 0, background: "#fff", borderTop: "1px solid var(--qs-line)",
        display: "flex", paddingBottom: "env(safe-area-inset-bottom)" }} aria-label={t("手机版导航")}>
        {TABS.map(([k, lb]) => (
          <button key={k} type="button" onClick={() => setTab(k)} aria-current={tab === k ? "page" : undefined}
            style={{ flex: 1, height: 54, border: "none", background: "none", fontSize: 14, fontFamily: "inherit",
              color: tab === k ? "var(--qs-acc)" : "var(--qs-ink2)", fontWeight: tab === k ? 600 : 400 }}>{t(lb)}</button>))}
      </nav>
    </div>
  );
}

function MobileLogin({ onDone }: { onDone: () => void }) {
  useLang();
  const [f, setF] = useState({ account: (() => { try { return localStorage.getItem("qk_account") || ""; } catch { return ""; } })(), password: "", code: "" });
  const [tfa, setTfa] = useState(false);
  const [msg, setMsg] = useState("");
  const [busy, setBusy] = useState(false);
  const go = async () => {
    if (busy) return;
    setBusy(true); setMsg("");
    try {
      const r: any = await api.login(f.account.trim(), f.password, tfa ? f.code.trim() : "");
      if (r?.token) { setToken(r.token); onDone(); } else setMsg(t("登录失败，请重试"));
    } catch (e: any) {
      if (e?.status === 428 && e?.twofa) { setTfa(true); setMsg(e?.detail ? td(e.detail) : t("请输入验证器 App 里的 6 位验证码（或一个恢复码）")); }
      else if (e?.status === 428) setMsg(e?.detail ? td(e.detail) : t("新设备登录需要确认，请在受信任的设备上允许后再次登录"));
      else setMsg(e?.detail ? td(e.detail) : t("账号或密码不对"));
    } finally { setBusy(false); }
  };
  return (
    <div className="qs" style={{ minHeight: "100dvh", background: "#fff", display: "grid", placeItems: "center", padding: 16 }}>
      <form onSubmit={(e) => { e.preventDefault(); void go(); }} style={{ width: "100%", maxWidth: 360, display: "grid", gap: 12 }}>
        <b style={{ fontSize: 22, textAlign: "center" }}>Lucia</b>
        <div style={{ textAlign: "center", color: "var(--qs-ink2)", fontSize: 13 }}>{t("手机版：审批、看数据、看通知")}</div>
        <input className="qs-input" autoComplete="username" placeholder={t("账号")} value={f.account} onChange={(e) => setF({ ...f, account: e.target.value })} />
        <input className="qs-input" type="password" autoComplete="current-password" placeholder={t("密码")} value={f.password}
          onChange={(e) => setF({ ...f, password: e.target.value })} />
        {tfa && <input className="qs-input" inputMode="numeric" autoComplete="one-time-code" placeholder={t("验证器 6 位验证码 / 恢复码")}
          value={f.code} onChange={(e) => setF({ ...f, code: e.target.value })} />}
        {msg && <div role="alert" style={{ color: "var(--qs-warn)", fontSize: 13 }}>{msg}</div>}
        <QsBtn kind="pri" type="submit" disabled={busy || !f.account.trim() || !f.password}>{t("登录")}</QsBtn>
        <div style={{ color: "var(--qs-ink3)", fontSize: 12, textAlign: "center" }}>{t("在浏览器菜单里选「添加到主屏幕」，下次一点就打开")}</div>
      </form>
    </div>
  );
}

function MApprovals({ role }: { role: string }) {
  useLang();
  const [rows, setRows] = useState<any[] | null>(null);
  const [mini, setMini] = useState<any[]>([]);
  const [st, setSt] = useState<"loading" | "ok" | "none" | "old" | "err">("loading");
  const [err, setErr] = useState("");
  const [actErr, setActErr] = useState("");   // 批准 / 驳回没成功——单独一行显示（原来写进 err 但只有整卡读失败才显示＝静默失败）
  const [busy, setBusy] = useState(false);
  const [open, setOpen] = useState<number | null>(null);
  const load = useCallback(async () => {
    if (!role) return false;          // 角色还没读到：保持「载入中」，别先按员工口径请求
    let ok = false;
    try {
      const r: any = role === "boss" ? await api.approvalsList(0) : await api.approvalsBox("mine", 0);
      setRows(r?.items || []); ok = true; setSt("ok");
    } catch (e: any) {
      if (e?.status === 403) { setRows([]); setSt("none"); }
      else { setRows(null); setSt(e?.status === 404 ? "old" : "err"); setErr(loadErrMsg(e)); }
    }
    try { const m: any = await bizApi.miniInbox(); setMini(m?.items || []); } catch { setMini([]); }
    return ok;
  }, [role]);
  useEffect(() => { void load(); }, [load]);
  const decide = async (ticket: number, action: "approve" | "reject") => {
    if (busy) return;
    let comment = "";
    if (action === "reject") { const c = await uiConfirmNote(t("驳回这张单？可以写一句原因"), t("原因（可不填）")); if (c === null) return; comment = c; }
    else if (!(await uiConfirm(t("批准这张审批单？")))) return;
    setBusy(true); setActErr("");
    try { await api.approvalsDecide(ticket, action, comment); await load(); }
    catch (e: any) { if (!e?.cancelled) { alertLine(setActErr, e); await load(); } }   // 失败后重拉：单子可能已被别人批了 / 已过期
    finally { setBusy(false); }
  };
  const miniDecide = async (id: number, action: "approve" | "reject") => {
    if (busy) return;
    const c = action === "reject" ? await uiConfirmNote(t("驳回这条？可以写一句原因"), t("原因（可不填）")) : "";
    if (c === null) return;
    setBusy(true); setActErr("");
    try { await bizApi.miniDecide(id, action, c || ""); await load(); }
    catch (e: any) { if (!e?.cancelled) { alertLine(setActErr, e); await load(); } }
    finally { setBusy(false); }
  };
  const items = (rows || []).filter((r) => String(r.status || "PENDING").toUpperCase() === "PENDING");
  return (<>
    <QsCard title={t("待我审批")}>
      {actErr && <div role="alert" style={{ color: "var(--qs-warn)", fontSize: 13, padding: "4px 0 8px" }}>{actErr}</div>}
      {st === "loading" ? [0, 1].map((i) => <QsSkelRow key={i} i={i} />)
        : st === "old" ? <div className="qs-note">{t("需要升级服务端后才能在手机上审批")}</div>
        : st === "err" ? <LoadFail msg={err} onRetry={() => { setSt("loading"); void load(); }} />
        : st === "none" ? <div className="qs-note">{t("你不在审批链上，没有要你批的单子。")}</div>
        : !items.length ? <div className="qs-note">{t("没有待审批的单子。")}</div>
        : items.map((r, i) => (
          <QsRow key={r.ticket || r.ticket_id || i} i={i} first={i === 0} title={`#${r.ticket ?? r.ticket_id} · ${td(String(r.task || r.task_text || "")).slice(0, 60)}`}
            desc={[td(String(r.reason || "")), String(r.requester || "")].filter(Boolean).join(" · ")}>
            {/* 列表只给前 60 字——价格类单子没有明细就得批。「看明细」读全文与改价 / 导入明细（与电脑版同一个接口同一份显示） */}
            <div style={{ marginTop: 6 }}>
              <QsBtn sm onClick={() => setOpen(open === Number(r.ticket ?? r.ticket_id) ? null : Number(r.ticket ?? r.ticket_id))}>
                {open === Number(r.ticket ?? r.ticket_id) ? t("收起明细") : t("看明细")}</QsBtn>
            </div>
            {open === Number(r.ticket ?? r.ticket_id) && <MApprovalDetail ticket={Number(r.ticket ?? r.ticket_id)} price={isPriceItem(r)} />}
            {r.agent === "content_pub"
              ? <div className="qs-note" style={{ marginTop: 6 }}>{t("对外发布的内容要在电脑版「内容中心」预览里亲眼看过再确认")}</div>
              : r.readonly || (r.can && r.can.approve === false && r.can.reject === false) ? null
              : <div style={{ display: "flex", gap: 8, marginTop: 8 }}>
                  <QsBtn sm kind="pri" disabled={busy} onClick={() => decide(Number(r.ticket ?? r.ticket_id), "approve")}>{t("批准")}</QsBtn>
                  <QsBtn sm kind="danger" disabled={busy} onClick={() => decide(Number(r.ticket ?? r.ticket_id), "reject")}>{t("驳回")}</QsBtn>
                </div>}
          </QsRow>))}
    </QsCard>
    {mini.length > 0 && (
      <QsCard title={t("小应用审批")}>
        {mini.map((r, i) => (
          <QsRow key={r.id} i={i} first={i === 0} title={`${td(r.app_name)} · ${r.by_name || ""}`} desc={td(r.step_name || "")}>
            <div style={{ display: "flex", gap: 8, marginTop: 8 }}>
              <QsBtn sm kind="pri" disabled={busy} onClick={() => miniDecide(r.id, "approve")}>{t("批准")}</QsBtn>
              <QsBtn sm kind="danger" disabled={busy} onClick={() => miniDecide(r.id, "reject")}>{t("驳回")}</QsBtn>
            </div>
          </QsRow>))}
      </QsCard>)}
  </>);
}

/** 价格类审批单（改价页 / 价格导入·撤销 / 改价工具）：明细读不到时提示去电脑版看完再批。 */
function isPriceItem(r: any): boolean {
  return r?.agent === "price_page" || /价/.test(String(r?.task || r?.task_text || ""));
}

function MApprovalDetail({ ticket, price }: { ticket: number; price: boolean }) {
  useLang();
  const [d, setD] = useState<any>(null);
  const [st, setSt] = useState<"loading" | "ok" | "old" | "err">("loading");
  const [err, setErr] = useState("");
  const load = useCallback(async () => {
    setSt("loading");
    try { setD(await api.approvalDetail(ticket)); setSt("ok"); }
    catch (e: any) { setSt(e?.status === 404 ? "old" : "err"); setErr(loadErrMsg(e)); }
  }, [ticket]);
  useEffect(() => { void load(); }, [load]);
  if (st === "loading") return <QsSkelRow i={0} />;
  if (st === "old") return <div className="qs-note">{price ? t("手机上暂时看不到这张单子的明细，价格类单子请到电脑版看完明细再批。") : t("手机上暂时看不到这张单子的明细，请到电脑版查看。")}</div>;
  if (st === "err") return <LoadFail msg={err} onRetry={() => { void load(); }} />;
  return (
    <div style={{ marginTop: 6 }}>
      <div style={{ fontSize: 13.5, lineHeight: 1.6, whiteSpace: "pre-wrap", wordBreak: "break-word" }}>{td(String(d?.task || d?.reason || ""))}</div>
      <PayloadView d={d?.detail} />
      <StepsTimeline steps={d?.steps} />
      {price && !d?.detail && <div className="qs-note">{t("这张单子没有逐项明细；价格类单子如需逐行核对，请到电脑版「价格管理」查看。")}</div>}
    </div>
  );
}

function alertLine(set: (s: string) => void, e: any) {
  set(td(String(e?.detail || "")) || t("操作没成功，请稍后再试"));
}

function MData({ role }: { role: string }) {
  useLang();
  const [d, setD] = useState<any>(null);
  const [st, setSt] = useState<"loading" | "ok" | "deny" | "old" | "err">("loading");
  const [err, setErr] = useState("");
  const load = useCallback(async () => {
    if (!role) return;                // 角色还没读到
    if (role !== "boss" && role !== "manager") { setSt("deny"); return; }
    try { setD(await api.salesOverview()); setSt("ok"); }
    catch (e: any) { setSt(e?.status === 403 ? "deny" : e?.status === 404 ? "old" : "err"); setErr(loadErrMsg(e)); }
  }, [role]);
  useEffect(() => { void load(); }, [load]);
  const money = (v: any) => (typeof v === "number" ? v.toLocaleString(undefined, { maximumFractionDigits: 0 }) : String(v ?? "—"));
  return (
    <QsCard title={t("近 30 天经营")}>
      {st === "loading" ? [0, 1].map((i) => <QsSkelRow key={i} i={i} />)
        : st === "deny" ? <div className="qs-note">{t("经营数据只有老板和经理能看。")}</div>
        : st === "old" ? <div className="qs-note">{t("需要升级服务端后才能在手机上看数据")}</div>
        : st === "err" ? <LoadFail msg={err} onRetry={() => { setSt("loading"); void load(); }} />
        : <>
          <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 10 }}>
            {[["销售额", money(d?.revenue)], ["订单数", money(d?.orders)], ["客单价", money(d?.avg_order)],
              ["回款率", typeof d?.collection_rate === "number" ? `${Math.round(d.collection_rate * (d.collection_rate <= 1 ? 100 : 1))}%` : "—"]].map(([k, v]) => (
              <div key={k} style={{ background: "#faf9fc", border: "1px solid var(--qs-line)", borderRadius: 12, padding: 12 }}>
                <div style={{ fontSize: 12, color: "var(--qs-ink2)" }}>{t(k)}</div>
                <div style={{ fontSize: 20, fontWeight: 600, marginTop: 4 }}>{v}</div>
              </div>))}
          </div>
          {(d?.top_sales || []).length > 0 && <>
            <div className="qs-sec" style={{ marginTop: 12 }}><b>{t("销售排行")}</b></div>
            {(d.top_sales as any[]).map((s, i) => (
              <QsRow key={i} i={i} first={i === 0} title={String(s.name || s.sales_person || s.person || "")}
                right={<span>{money(s.amount ?? s.revenue ?? s.total)}</span>} />))}
          </>}
        </>}
    </QsCard>
  );
}

function MNotify() {
  useLang();
  const [items, setItems] = useState<any[] | null>(null);
  const [st, setSt] = useState<"loading" | "ok" | "old" | "err">("loading");
  const [err, setErr] = useState("");
  const load = useCallback(async () => {
    try {
      const r: any = await api.notifyCenter();
      const unread = Number(r?.unread || 0);
      setItems((r?.items || []).map((it: any, i: number) => toNotifyView(it, i, unread))); setSt("ok");
    } catch (e: any) { setItems(null); setSt(e?.status === 404 ? "old" : "err"); setErr(loadErrMsg(e)); }
  }, []);
  useEffect(() => { void load(); }, [load]);
  return (
    <QsCard title={t("通知")} action={items?.some((x) => x.unread) ? <QsBtn sm onClick={async () => { try { await api.notifyCenterRead(); await load(); } catch { /* 下次再读 */ } }}>{t("全部已读")}</QsBtn> : undefined}>
      {st === "loading" ? [0, 1].map((i) => <QsSkelRow key={i} i={i} />)
        : st === "old" ? <div className="qs-note">{t("需要升级服务端后才能在手机上看通知")}</div>
        : st === "err" ? <LoadFail msg={err} onRetry={() => { setSt("loading"); void load(); }} />
        : !(items || []).length ? <div className="qs-note">{t("没有通知。")}</div>
        : (items || []).slice(0, 60).map((n, i) => (
          <QsRow key={n.id || i} i={i} first={i === 0} title={td(n.title)}
            tag={n.unread ? <>{" "}<QsPill tone="acc">{t("未读")}</QsPill></> : undefined}
            desc={td(n.summary || "")} why={n.ts ? new Date(n.ts * 1000).toLocaleString() : undefined}
            onClick={n.unread ? async () => { try { await api.notifyCenterRead(n.id); await load(); } catch { /* 下次再读 */ } } : undefined} />))}
    </QsCard>
  );
}
