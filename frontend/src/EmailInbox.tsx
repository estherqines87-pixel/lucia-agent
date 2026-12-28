// 邮件：客户来信 → AI 同事起草 → 人在这里看确认卡后才发出（「渠道与数据」页的一个页签·只 2.0 外壳）。老板 + 经理能看信
// / 改稿 / 发送；接入邮箱 / 断开 / 规则只有老板（接入要再验身·后端也是这么判）。发送一定先打开「确认卡」（收件人 / 主题
// / 正文原样·正文就是真正会发出去的那一版）→ 确认令牌只对这一版内容有效 10 分钟；碰到需要审批的内容（返点 / 大额 / 管制
// …）后端先落审批单不发，老板批准后回来再点一次发送。读接口失败分三态：404＝需要升级服务端；其它＝LoadFail；读到才显示。
// 不用原生 prompt / confirm / alert。
import { useCallback, useEffect, useState, type CSSProperties } from "react";
import { b6Api } from "./api";
import { uiConfirm } from "./confirm";
import { t, td, tDemo, useLang } from "./i18n";
import { LoadFail, loadErrMsg } from "./panelState";
import SegSlide from "./SegSlide";
import { QsBtn, QsCard, QsPill, QsRow, QsSkelRow } from "./SysUI";

type Filter = "drafted" | "attention" | "sent" | "all";
const STATUS_LABEL: Record<string, string> = {
  new: "处理中", drafted: "待确认", notify: "需要你看", draft_failed: "起草没成", pending_approval: "等审批",
  sent: "已发出", send_failed: "发送失败", handled: "已处理", skipped: "已跳过",
};
const STATUS_TONE: Record<string, "ok" | "bad" | "off" | "acc"> = {
  drafted: "acc", notify: "bad", draft_failed: "bad", send_failed: "bad", pending_approval: "off", sent: "ok", handled: "ok",
};
const ATTENTION = new Set(["notify", "draft_failed", "send_failed", "pending_approval"]);
const FIELD_LABEL: Record<string, string> = {
  EMAIL_IMAP_HOST: "收信服务器（IMAP）", EMAIL_IMAP_PORT: "收信端口（默认 993）", EMAIL_IMAP_SECURITY: "收信加密方式",
  EMAIL_SMTP_HOST: "发信服务器（SMTP）", EMAIL_SMTP_PORT: "发信端口（默认 465）", EMAIL_SMTP_SECURITY: "发信加密方式",
  EMAIL_USER: "邮箱账号", EMAIL_PASSWORD: "密码或授权码", EMAIL_FROM: "发件地址（与账号相同可不填）", EMAIL_FROM_NAME: "发件人名称（可不填）",
};
const SEC_FIELDS = new Set(["EMAIL_IMAP_SECURITY", "EMAIL_SMTP_SECURITY"]);
const ACTION_LABEL: Record<string, string> = { draft: "自动起草", notify: "只提醒我", skip: "不处理" };
const DEMO_ITEMS: any[] = [
  { id: 3, status: "drafted", from_name: "Noah Bennett", from_addr: "no•••@example.com", subject: "询价：维C泡腾片 200 盒", received_at: Date.now() / 1000 - 1800, has_draft: true },
  { id: 2, status: "notify", from_name: "财务部", from_addr: "fi•••@example.com", subject: "发票抬头确认", received_at: Date.now() / 1000 - 7200 },
  { id: 1, status: "sent", from_name: "Grace Miller", from_addr: "gr•••@example.com", subject: "发货时间", received_at: Date.now() / 1000 - 86400 },
];
const area: CSSProperties = { width: "100%", boxSizing: "border-box", minHeight: 160, borderRadius: 12, border: "1px solid #ebe9f1",
  padding: "10px 12px", fontSize: 13.5, lineHeight: 1.6, fontFamily: "inherit", color: "#18171d", background: "#faf9fc", resize: "vertical" };
const input: CSSProperties = { width: "100%", boxSizing: "border-box", height: 34, borderRadius: 10, border: "1px solid #ebe9f1", padding: "0 10px",
  fontSize: 13.5, fontFamily: "inherit", color: "#18171d", background: "#faf9fc" };
const pre: CSSProperties = { whiteSpace: "pre-wrap", overflowWrap: "anywhere", fontSize: 13.5, lineHeight: 1.65, margin: 0, color: "#18171d" };

function when(ts?: number): string {
  if (!ts) return "";
  try { return new Date(ts * 1000).toLocaleString(); } catch { return ""; }
}

// 后端「邮件通道已被关闭（企业总开关），请先在设置里打开」——界面上没有这个开关，改成真实入口（对话里开）
const EMAIL_OFF = "邮件通道已被关闭（企业总开关），请先在设置里打开";
function emailWhy(why: string): string {
  return why === EMAIL_OFF ? "邮件通道已被关闭（企业总开关）。老板可以对 Nova 或 Esther 说「打开邮件通道」重新打开。" : why;
}
export default function EmailInbox({ demo, isBoss, notify }: { demo?: boolean; isBoss?: boolean; notify: (m: string) => void }) {
  useLang();
  const [st, setSt] = useState<any>(demo ? { configured: true, available: true, running: true, mailbox: "service@example.com" } : null);
  const [err, setErr] = useState<any>(null);
  const [filter, setFilter] = useState<Filter>("drafted");
  const [items, setItems] = useState<any[] | null>(demo ? tDemo(DEMO_ITEMS) : null);   // E5-3：演示数据跟界面语言（只查词典·真实数据不经过）
  const [listErr, setListErr] = useState<any>(null);
  const [open, setOpen] = useState<any>(null);         // 打开的那一封（含正文 / 草稿）
  const [draft, setDraft] = useState("");
  const [card, setCard] = useState<any>(null);         // 确认卡
  const [busy, setBusy] = useState(false);

  const loadStatus = useCallback(() => {
    if (demo) return;
    setErr(null);
    b6Api.emailStatus().then(setSt).catch((e: any) => setErr(e || {}));
  }, [demo]);
  const loadList = useCallback(() => {
    if (demo) return;
    setListErr(null);
    b6Api.emailList().then((r: any) => setItems(Array.isArray(r?.items) ? r.items : [])).catch((e: any) => setListErr(e || {}));
  }, [demo]);
  useEffect(loadStatus, [loadStatus]);
  useEffect(() => { if (st?.configured) loadList(); }, [st?.configured, loadList]);

  const shown = (items || []).filter((m) => filter === "all" ? true : filter === "drafted" ? m.status === "drafted"
    : filter === "sent" ? m.status === "sent" : ATTENTION.has(m.status));
  const openOne = async (m: any) => {
    setCard(null);
    if (demo) { setOpen({ ...m, body: t("你好，想订 200 盒，什么时候能发货？"), draft: t("您好，感谢来信！200 盒有现货，同事核实发货时间后尽快回复您。") }); setDraft(t("您好，感谢来信！200 盒有现货，同事核实发货时间后尽快回复您。")); return; }
    try { const full = await b6Api.emailGet(m.id); setOpen(full); setDraft(full?.draft || ""); }
    catch (e: any) { notify(loadErrMsg(e) ? td(loadErrMsg(e)) : t("暂时读不到，请稍后再试")); }
  };
  const run = async (fn: () => Promise<any>, ok?: string): Promise<any> => {
    if (demo) { notify(t("演示模式不会真的发出")); return null; }
    setBusy(true);
    try { const r = await fn(); if (ok) notify(ok); return r; }
    catch (e: any) { if (!e?.cancelled) notify(loadErrMsg(e) ? td(loadErrMsg(e)) : t("没有成功，请稍后再试")); return null; }
    finally { setBusy(false); }
  };
  const saveDraft = async () => { const r = await run(() => b6Api.emailSaveDraft(open.id, draft), t("已保存")); if (r) { setOpen(r); loadList(); } };
  const redraft = async () => {
    const r = await run(() => b6Api.emailRedraft(open.id));
    if (r?.ok && r.message) { setOpen(r.message); setDraft(r.message.draft || ""); loadList(); } else if (r?.note) notify(td(r.note));
  };
  const handled = async () => { const r = await run(() => b6Api.emailHandled(open.id)); if (r) { notify(td(r.note || "")); setOpen(null); loadList(); } };
  const openCard = async () => {
    if (open?.draft !== draft) { const saved = await run(() => b6Api.emailSaveDraft(open.id, draft)); if (!saved) return; setOpen(saved); }
    const c = await run(() => b6Api.emailPreview(open.id));
    if (c) setCard(c);
  };
  const send = async () => {
    const r = await run(() => b6Api.emailSend(open.id, card.token));
    if (!r) return;
    notify(td(r.note || ""));
    if (r.status === "sent" || r.status === "approval") { setCard(null); setOpen(null); loadList(); }
  };

  if (err) return err.status === 404
    ? <QsCard title={t("邮件")}><div style={{ color: "#c2410c", fontSize: 13.5 }}>{t("需要先升级服务端，才能在这里使用邮件")}</div></QsCard>
    : <QsCard title={t("邮件")}><LoadFail msg={loadErrMsg(err)} onRetry={loadStatus} /></QsCard>;
  if (!st) return <QsCard title={t("邮件")}><QsSkelRow i={0} /><QsSkelRow i={1} /></QsCard>;
  if (!st.configured) return isBoss ? <EmailConnect st={st} onDone={loadStatus} notify={notify} />
    : <QsCard title={t("邮件")}><div style={{ fontSize: 13.5, color: "#55535f" }}>{t("公司邮箱还没有接入，请老板在这里接入后使用")}</div></QsCard>;

  return (<>
    <QsCard title={t("邮件")} sub={st.mailbox || ""}
      action={<SegSlide size="sm" value={filter} onChange={(k) => { setFilter(k); setOpen(null); setCard(null); }}
        options={[["drafted", t("待确认")], ["attention", t("需要你看")], ["sent", t("已发出")], ["all", t("全部")]]} />}>
      {!st.running && <div style={{ color: "#c2410c", fontSize: 13, padding: "4px 2px 8px" }}>{st.unavailable_reason ? td(emailWhy(st.unavailable_reason)) : t("邮箱暂时没有在收信，请检查接入设置")}</div>}
      {st.last_error ? <div style={{ color: "#c2410c", fontSize: 13, padding: "0 2px 8px" }}>{t("最近一次收信没有成功，系统会自动重试")}</div> : null}
      {listErr ? <LoadFail msg={loadErrMsg(listErr)} onRetry={loadList} />
        : items === null ? <><QsSkelRow i={0} /><QsSkelRow i={1} /></>
          : shown.length === 0 ? <div style={{ fontSize: 13.5, color: "#8d8a99", padding: "10px 2px" }}>{t("这一栏现在没有邮件")}</div>
            : shown.map((m, i) => (
              <QsRow key={m.id} i={i} first={i === 0} go onClick={() => void openOne(m)}
                title={<>{m.subject || t("（无主题）")}</>}
                tag={<span style={{ marginLeft: 8 }}><QsPill tone={STATUS_TONE[m.status] || "off"}>{t(STATUS_LABEL[m.status] || m.status)}</QsPill></span>}
                desc={`${m.from_name || ""} ${m.from_addr || ""} · ${when(m.received_at)}`} />
            ))}
    </QsCard>
    {open && (
      <QsCard title={open.subject || t("（无主题）")} sub={`${open.from_name || ""} ${open.from_addr || ""}`}
        action={<QsBtn sm onClick={() => { setOpen(null); setCard(null); }}>{t("收起")}</QsBtn>}>
        {open.injection && open.injection !== "none" && (
          <div style={{ color: "#c2410c", fontSize: 13, marginBottom: 8 }}>{t("这封来信里有疑似指挥 AI 的话，已当作普通资料处理，请留意内容")}</div>
        )}
        <div style={{ fontSize: 12.5, color: "#8d8a99", marginBottom: 4 }}>{t("来信")}</div>
        <pre style={{ ...pre, maxHeight: 280, overflowY: "auto", background: "#faf9fc", borderRadius: 12, padding: "10px 12px" }}>{open.body || ""}</pre>
        {Array.isArray(open.attachments) && open.attachments.length > 0 && (
          <div style={{ fontSize: 12.5, color: "#55535f", marginTop: 6 }}>{t("附件（没有下载内容，请在邮箱里查看）")}：{open.attachments.map((a: any) => a.name).filter(Boolean).join("、")}</div>
        )}
        {open.status === "sent" ? <div style={{ fontSize: 13.5, color: "#15803d", marginTop: 12 }}>{t("已发出")} · {when(open.sent_at)}</div> : (<>
          <div style={{ fontSize: 12.5, color: "#8d8a99", margin: "12px 0 4px" }}>{t("回复稿（AI 同事起草·可以直接改）")}</div>
          <textarea style={area} value={draft} onChange={(e) => { setDraft(e.target.value); setCard(null); }} />
          {!card ? (
            <div style={{ display: "flex", gap: 8, flexWrap: "wrap", marginTop: 10 }}>
              <QsBtn kind="pri" disabled={busy || !draft.trim()} onClick={() => void openCard()}>{t("打开确认卡")}</QsBtn>
              <QsBtn disabled={busy || open.draft === draft} onClick={() => void saveDraft()}>{t("保存回复稿")}</QsBtn>
              <QsBtn disabled={busy} onClick={() => void redraft()}>{t("重新起草")}</QsBtn>
              <QsBtn disabled={busy} onClick={() => void handled()}>{t("标记已处理")}</QsBtn>
            </div>
          ) : (
            <div style={{ marginTop: 12, border: "1px solid #ebe9f1", borderRadius: 14, padding: "12px 14px" }}>
              <div style={{ fontWeight: 600, fontSize: 14, marginBottom: 8 }}>{t("确认卡：下面就是会发出去的内容")}</div>
              <div style={{ fontSize: 13, color: "#55535f" }}>{t("收件人")}：{card.to}</div>
              <div style={{ fontSize: 13, color: "#55535f", marginBottom: 8 }}>{t("主题")}：{card.subject}</div>
              <pre style={{ ...pre, background: "#faf9fc", borderRadius: 12, padding: "10px 12px" }}>{card.body}</pre>
              {card.rx_blocked && <div style={{ color: "#c2410c", fontSize: 13, marginTop: 8 }}>{t("邮件里出现了受管制品类和价格（或数字），不能发送，请把数字删掉或改稿后再发")}</div>}
              {card.risk?.hit && !card.rx_blocked && <div style={{ color: "#c2410c", fontSize: 13, marginTop: 8 }}>{t("这封邮件碰到了需要审批的内容，点发送会先提交审批，老板批准后才会发出")}：{td(card.risk.reason || "")}</div>}
              <div style={{ display: "flex", gap: 8, flexWrap: "wrap", marginTop: 10 }}>
                <QsBtn kind="pri" disabled={busy || card.rx_blocked} onClick={() => void send()}>{card.risk?.hit ? t("提交审批") : t("确认发送")}</QsBtn>
                <QsBtn disabled={busy} onClick={() => setCard(null)}>{t("返回修改")}</QsBtn>
              </div>
            </div>
          )}
        </>)}
      </QsCard>
    )}
    {isBoss && !demo && <EmailRules notify={notify} onDisconnected={loadStatus} />}
    {isBoss && !demo && <EmailReceipt notify={notify} />}
  </>);
}

function EmailConnect({ st, onDone, notify }: { st: any; onDone: () => void; notify: (m: string) => void }) {
  useLang();
  const [vals, setVals] = useState<Record<string, string>>({ EMAIL_IMAP_SECURITY: "ssl", EMAIL_SMTP_SECURITY: "ssl" });
  const [busy, setBusy] = useState(false);
  const [res, setRes] = useState<any>(null);
  const bad = new Set<string>(Array.isArray(res?.fields) ? res.fields : []);
  const save = async () => {
    setBusy(true); setRes(null);
    try { const r = await b6Api.emailConnect(vals); setRes(r); if (r?.status === "done") { notify(td(r.note || "")); onDone(); } }
    catch (e: any) { if (!e?.cancelled) setRes({ status: "failed", reason: loadErrMsg(e) }); }
    finally { setBusy(false); }
  };
  return (
    <QsCard title={t("接入公司邮箱")}>
      {!st.available && <div style={{ color: "#c2410c", fontSize: 13.5, marginBottom: 8 }}>{td(st.unavailable_reason || "")}</div>}
      <ol style={{ margin: "0 0 12px", paddingLeft: 20, fontSize: 13.5, lineHeight: 1.7, color: "#18171d" }}>
        <li>{t("在邮箱设置里打开 IMAP / SMTP，很多邮箱要生成「授权码」或「应用专用密码」代替登录密码")}</li>
        <li>{t("AI 同事只读收件箱、不会把邮件标成已读；新来的客户邮件会自动起草回复")}</li>
        <li>{t("每一封都要有人在这里看过确认卡才会发出；碰到返点、大额等内容还要老板审批")}</li>
      </ol>
      {(Array.isArray(st.fields) ? st.fields : []).map((f: any) => (
        <label key={f.name} style={{ display: "block", marginBottom: 10 }}>
          <div style={{ fontSize: 13, color: bad.has(f.name) ? "#c2410c" : "#55535f", marginBottom: 4 }}>{t(FIELD_LABEL[f.name] || f.name)}</div>
          {SEC_FIELDS.has(f.name) ? (
            <SegSlide size="sm" value={(vals[f.name] || "ssl") as "ssl" | "starttls"} onChange={(k) => setVals({ ...vals, [f.name]: k })}
              options={[["ssl", "SSL/TLS"], ["starttls", "STARTTLS"]]} />
          ) : (
            <input style={{ ...input, borderColor: bad.has(f.name) ? "#c2410c" : "#ebe9f1" }} autoComplete="off" spellCheck={false}
              type={f.name === "EMAIL_PASSWORD" ? "password" : "text"} value={vals[f.name] || ""}
              onChange={(e) => setVals({ ...vals, [f.name]: e.target.value })} />
          )}
        </label>
      ))}
      <QsBtn kind="pri" disabled={busy || !st.available} onClick={() => void save()}>{busy ? t("正在检查…") : t("保存并检查")}</QsBtn>
      {res?.status === "failed" && <div style={{ color: "#c2410c", fontSize: 13.5, marginTop: 10 }}>{res.reason ? td(res.reason) : t("没有保存成功，请稍后再试")}</div>}
    </QsCard>
  );
}

function EmailRules({ notify, onDisconnected }: { notify: (m: string) => void; onDisconnected: () => void }) {
  useLang();
  const [d, setD] = useState<any>(null);
  const [err, setErr] = useState<any>(null);
  const [busy, setBusy] = useState(false);
  const load = useCallback(() => { setErr(null); b6Api.emailRules().then(setD).catch((e: any) => setErr(e || {})); }, []);
  useEffect(load, [load]);
  const set = (i: number, k: string, v: string) => setD({ ...d, rules: d.rules.map((r: any, j: number) => j === i ? { ...r, [k]: v } : r) });
  const save = async () => {
    setBusy(true);
    try { setD(await b6Api.emailSetRules(d.rules, d.default_action)); notify(t("已保存")); }
    catch (e: any) { notify(loadErrMsg(e) ? td(loadErrMsg(e)) : t("没有成功，请稍后再试")); }
    finally { setBusy(false); }
  };
  const disconnect = async () => {
    if (!(await uiConfirm(t("断开后不再读取新邮件，本机会删除邮箱密码。确定断开吗？")))) return;
    try { const r = await b6Api.emailDisconnect(); notify(td(r?.note || "")); onDisconnected(); }
    catch (e: any) { notify(loadErrMsg(e) ? td(loadErrMsg(e)) : t("没有成功，请稍后再试")); }
  };
  if (err) return <QsCard title={t("邮件规则")}>{err.status === 404 ? <div style={{ color: "#c2410c", fontSize: 13.5 }}>{t("需要先升级服务端，才能在这里使用邮件")}</div> : <LoadFail msg={loadErrMsg(err)} onRetry={load} />}</QsCard>;
  if (!d) return null;
  const opts: Array<["draft" | "notify" | "skip", string]> = [["draft", t(ACTION_LABEL.draft)], ["notify", t(ACTION_LABEL.notify)], ["skip", t(ACTION_LABEL.skip)]];
  return (
    <QsCard title={t("邮件规则")} sub={t("从上往下第一条对上的为准")}
      action={<QsBtn sm kind="danger" onClick={() => void disconnect()}>{t("断开邮箱")}</QsBtn>}>
      {(d.rules || []).map((r: any, i: number) => (
        <div key={i} style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap", marginBottom: 8 }}>
          <input style={{ ...input, flex: "1 1 160px" }} placeholder={t("发件人或 @域名")} value={r.match_from || ""} onChange={(e) => set(i, "match_from", e.target.value)} />
          <input style={{ ...input, flex: "1 1 140px" }} placeholder={t("主题包含")} value={r.match_subject || ""} onChange={(e) => set(i, "match_subject", e.target.value)} />
          <SegSlide size="sm" value={(r.action || "draft") as "draft" | "notify" | "skip"} onChange={(k) => set(i, "action", k)} options={opts} />
          <QsBtn sm onClick={() => setD({ ...d, rules: d.rules.filter((_: any, j: number) => j !== i) })}>{t("删除")}</QsBtn>
        </div>
      ))}
      <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap", margin: "6px 0 10px" }}>
        <span style={{ fontSize: 13, color: "#55535f" }}>{t("其它来信")}</span>
        <SegSlide size="sm" value={(d.default_action || "draft") as "draft" | "notify" | "skip"} onChange={(k) => setD({ ...d, default_action: k })} options={opts} />
      </div>
      <div style={{ display: "flex", gap: 8 }}>
        <QsBtn disabled={(d.rules || []).length >= 50} onClick={() => setD({ ...d, rules: [...(d.rules || []), { match_from: "", match_subject: "", action: "notify" }] })}>{t("加一条规则")}</QsBtn>
        <QsBtn kind="pri" disabled={busy} onClick={() => void save()}>{t("保存规则")}</QsBtn>
      </div>
    </QsCard>
  );
}

// 自动回执：出厂关。老板打开后，收到新来信自动回一封老板写死的固定文字（不经 AI）；同一发件人 24 小时最多一封、计入「对
// 外消息」的自动操作上限；AI 起草的回信照旧要有人确认才发。保存 / 开关要再验身。
function EmailReceipt({ notify }: { notify: (m: string) => void }) {
  useLang();
  const [d, setD] = useState<any>(null);
  const [err, setErr] = useState<any>(null);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState("");
  const load = useCallback(() => { setErr(null); b6Api.emailReceipt().then(setD).catch((e: any) => setErr(e || {})); }, []);
  useEffect(load, [load]);
  const save = async (on: boolean) => {
    setBusy(true); setMsg("");
    try {
      const r = await b6Api.emailSetReceipt(on, d.subject || "", d.text || "");
      if (r?.status === "done") { setD(r); notify(td(r.note || "")); }
      else setMsg(r?.note ? td(r.note) : t("没有保存成功，请稍后再试"));
    } catch (e: any) { if (!e?.cancelled) setMsg(loadErrMsg(e) ? td(loadErrMsg(e)) : t("没有成功，请稍后再试")); }
    finally { setBusy(false); }
  };
  if (err) return <QsCard title={t("自动回执")}>{err.status === 404 ? <div style={{ color: "#c2410c", fontSize: 13.5 }}>{t("需要先升级服务端，才能使用自动回执")}</div> : <LoadFail msg={loadErrMsg(err)} onRetry={load} />}</QsCard>;
  if (!d) return null;
  const maxText = Number(d.limits?.text) || 1000;
  const maxSubject = Number(d.limits?.subject) || 120;
  return (
    <QsCard title={t("自动回执")} sub={d.on ? t("已打开") : t("关着（出厂默认）")}>
      <div style={{ fontSize: 13.5, lineHeight: 1.7, color: "#55535f", marginBottom: 10 }}>
        {t("打开后，收到新来信会自动回一封下面这段固定文字（原样发出，不经 AI 改写）；同一发件人 24 小时最多一封，计入「对外消息」的自动操作上限。AI 起草的回信仍然要有人确认后才会发出。")}
      </div>
      {d.ops_off && <div style={{ color: "#c2410c", fontSize: 13.5, marginBottom: 8 }}>{td(d.ops_note || "")}</div>}
      <label style={{ display: "block", marginBottom: 10 }}>
        <div style={{ fontSize: 13, color: "#55535f", marginBottom: 4 }}>{t("回执主题")}</div>
        <input style={input} maxLength={maxSubject} value={d.subject || ""} onChange={(e) => setD({ ...d, subject: e.target.value })} />
      </label>
      <label style={{ display: "block", marginBottom: 10 }}>
        <div style={{ fontSize: 13, color: "#55535f", marginBottom: 4 }}>{t("回执内容")}</div>
        <textarea style={{ ...area, minHeight: 110 }} maxLength={maxText} value={d.text || ""}
          placeholder={t("例：您的来信已收到，我们会尽快由同事回复。")} onChange={(e) => setD({ ...d, text: e.target.value })} />
      </label>
      <div style={{ fontSize: 12.5, color: "#8a8794", marginBottom: 10 }}>
        {t("回执里不要写价格、返点这类内容；出现需要审批的内容或受管制品类带数字时，系统不会保存、也不会发出。")}
      </div>
      {msg && <div style={{ color: "#c2410c", fontSize: 13.5, marginBottom: 10 }}>{msg}</div>}
      <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
        <QsBtn kind="pri" disabled={busy || !(d.text || "").trim()} onClick={() => void save(true)}>{d.on ? t("保存修改") : t("保存并打开")}</QsBtn>
        <QsBtn disabled={busy} onClick={() => void save(false)}>{d.on ? t("关闭自动回执") : t("只保存，先不打开")}</QsBtn>
      </div>
    </QsCard>
  );
}
