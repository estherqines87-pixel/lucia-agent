// 安全值守（Argus·第 7 位 AI 同事·只对老板）——。页面 = 系统页设计系统（SysUI·qs-）同一套：瓷面白卡、圆角 20、列表行；悬
// 停不弹东西；导航与查看类按钮全部确定性直读接口（绝不交给 AI）；只有「和 Argus 说」这一栏用 AI（按积分扣·积分明细用途
// 「安全值守」）。紧急锁定 / 解锁 / 踢下线 / 一键删除 → 确认卡（再验身）。巡查结果读不到时不再显示「一切正常」——记下总
// 览读没读成功，404 按版本提示升级、其它如实说「暂时读不到」+ 重试；去掉常亮的「24 小时巡查中」；各块读不到分别说；回车
// 排除输入法；确认卡 409 / 410（已办过 / 已过期）当场移除；按钮防连点；首屏占位。
import { useCallback, useEffect, useState } from "react";
import AgentPixel from "./AgentPixel";
import AiNote from "./AiNote";   // 输入框下面一行「AI 同事可能会出错，重要信息请核对。」（与对话中枢同一个组件）
import ComputeRuns from "./ComputeRuns";   // 计算沙箱「计算记录」（只老板·查看程序要再验身）
import { api } from "./api";
import { t, td, tdSeg, useLang, tn } from "./i18n";
import { groupByDay, hm, QsDay, toDate } from "./listKit";
import SegSlide from "./SegSlide";
import { QsAi, QsBtn, QsCard, QsDot, QsIcon, QsPill, QsRow, QsSkelRow, QsStat, QsSwitch } from "./SysUI";
import { LoadFail, loadErrMsg } from "./panelState";

type Cat = { key: string; label: string; status: "ok" | "warn" | "bad" | "off"; open: number };
type Finding = { code: string; key: string; severity: string; title: string; detail: string; category: string;
  ts?: number; last?: number; type?: string; target?: string };
type Card = { id: string; kind: string; title: string; lines?: string[]; expires_at?: number };
type Msg = { who: "me" | "argus"; text: string; cards?: Card[] };

const SEV: Record<string, [string, "bad" | "acc" | "off" | "ok"]> = {
  high: ["需处理", "bad"], medium: ["需留意", "acc"], low: ["提醒", "off"], info: ["记录", "off"],
};
const CAT_STATE: Record<string, "ok" | "bad" | "off" | "wait"> = { ok: "ok", warn: "wait", bad: "bad", off: "off" };
const CAT_TEXT: Record<string, string> = { ok: "正常", warn: "需留意", bad: "需处理", off: "未开启" };
const TYPE_TEXT: Record<string, string> = { found: "发现", escalated: "升级", recovered: "已恢复", archived: "已归档" };
const DEMO_CATS: Cat[] = [["account", "账号安全"], ["privacy", "隐私保护"], ["attack", "防攻击"], ["system", "系统运行"],
  ["price", "价格红线"], ["auth", "对外授权"], ["settings", "安全设置"], ["staff", "员工异常"]]
  .map(([key, label]) => ({ key, label, status: key === "staff" ? "off" : key === "account" ? "warn" : "ok", open: key === "account" ? 1 : 0 }));
const DEMO_OPEN: Finding[] = [{ code: "acct.no_2fa", key: "acct.no2fa", severity: "low", title: "有管理账号没开二次验证",
  detail: "Olivia Hayes 还没开二次验证。建议在「个人资料 › 账户」里用手机验证器开启，密码被偷也登不进来。", category: "account",
  last: Math.floor(Date.now() / 1000) - 3600 }];

const errText = (e: any): string => td(String(e?.detail || "")) || t("操作没成功，请稍后再试");

export default function ArgusPage({ demo, narrow, notify }: { demo?: boolean; narrow?: boolean; notify: (m: string) => void }) {
  useLang();
  const [ov, setOv] = useState<any>(null);
  const [feed, setFeed] = useState<Finding[]>([]);
  const [lock, setLock] = useState<any>(null);
  const [devices, setDevices] = useState<any[]>([]);
  const [eg, setEg] = useState<any>(null);
  const [egDays, setEgDays] = useState<"7" | "30">("7");
  const [egOpen, setEgOpen] = useState<string>("");
  const [egLine, setEgLine] = useState<Array<{ day: string; count: number }>>([]);
  const [pv, setPv] = useState<any>(null);
  const [cards, setCards] = useState<Card[]>([]);
  const [busy, setBusy] = useState<string>("");
  const [msgs, setMsgs] = useState<Msg[]>([]);
  const [q, setQ] = useState("");
  const [asking, setAsking] = useState(false);
  const [ackOpen, setAckOpen] = useState(false);
  // 总览读没读成功：loading=首屏还没回 / ok / old=旧后端没有这组接口 / err=暂时读不到（ovErr=后端说明）
  const [ovState, setOvState] = useState<"loading" | "ok" | "old" | "err">(demo ? "ok" : "loading");
  const [ovErr, setOvErr] = useState("");
  const [bad, setBad] = useState<Record<string, boolean>>({});   // 其它几块（feed / devices / privacy / egress）谁读失败了

  const load = useCallback(async () => {
    if (demo) { setOv({ categories: DEMO_CATS, open: DEMO_OPEN, settings: { staff_watch: false }, bot: { configured: false } }); setOvState("ok"); return; }
    const [a, b, c, d, f] = await Promise.allSettled([api.argusOverview(), api.argusFeed(30), api.argusLock(),
      api.argusDevices(), api.argusPrivacy()]);
    if (a.status === "fulfilled") { setOv(a.value); setOvState("ok"); setOvErr(""); }
    else {
      const e: any = a.reason;
      // 404：旧后端没有安全值守（升级提示）；新后端回 404 = 别的原因 → 按「暂时读不到」
      if (e?.status === 404) setOvState((await api.backendAtLeast("1.3.73")) ? "err" : "old");
      else setOvState("err");
      setOvErr(loadErrMsg(e));
    }
    if (b.status === "fulfilled") setFeed((b.value as any)?.items || []);
    if (c.status === "fulfilled") setLock(c.value);
    if (d.status === "fulfilled") setDevices((d.value as any)?.members || []);
    if (f.status === "fulfilled") setPv(f.value);
    setBad((x) => ({ ...x, feed: b.status === "rejected", devices: d.status === "rejected", privacy: f.status === "rejected" }));
  }, [demo]);
  useEffect(() => { load(); }, [load]);
  useEffect(() => {
    if (demo) return;
    api.argusEgress(Number(egDays)).then((r) => { setEg(r); setBad((x) => ({ ...x, egress: false })); })
      .catch(() => { setEg(null); setBad((x) => ({ ...x, egress: true })); });
  }, [demo, egDays]);

  const propose = async (action: "lock" | "unlock" | "kick" | "purge", params: Record<string, unknown> = {}) => {
    if (demo) { notify(t("演示模式下不会真的执行")); return; }
    if (busy) return;
    setBusy(action);
    try {
      const r: any = await api.argusPropose(action, params);
      if (r?.card) setCards((cs) => [r.card, ...cs.filter((x) => x.id !== r.card.id)]);
    } catch (e: any) { notify(errText(e)); } finally { setBusy(""); }
  };
  const dropCard = (id: string) => {
    setCards((cs) => cs.filter((x) => x.id !== id));
    setMsgs((m) => m.map((x) => ({ ...x, cards: (x.cards || []).filter((y) => y.id !== id) })));
  };
  const confirmCard = async (c: Card) => {
    if (busy) return;
    setBusy(c.id);
    try {
      await api.sysActionConfirm(c.id);
      dropCard(c.id);
      notify(t("已执行"));
      await load();
    } catch (e: any) {
      if (e?.cancelled) return;                                  // 再验身点了取消：卡片留着，可以再点
      notify(errText(e));
      if (e?.status === 409 || e?.status === 410 || e?.status === 404) { dropCard(c.id); await load(); }   // 已办过 / 已过期 / 不在了
    } finally { setBusy(""); }
  };
  const cancelCard = async (c: Card) => {
    if (busy === c.id) return;
    dropCard(c.id);
    try { await api.sysActionCancel(c.id); } catch { /* 取消失败不影响：卡片 10 分钟后自动过期 */ }
  };
  const recheck = async () => {
    if (demo) { notify(t("演示模式下不会真的执行")); return; }
    if (busy) return;
    setBusy("recheck");
    try { await api.argusRecheck(); await load(); notify(t("已巡查一遍")); }
    catch (e: any) { notify(errText(e)); } finally { setBusy(""); }
  };
  const download = async (what: "report" | "egress") => {
    if (demo) { notify(t("演示模式下不会真的执行")); return; }
    if (busy) return;
    setBusy(`dl:${what}`);
    try { await api.argusDownload(what, Number(egDays)); } catch (e: any) { if (!e?.cancelled) notify(errText(e)); } finally { setBusy(""); }
  };
  const ask = async () => {
    const s = q.trim();
    if (!s || asking) return;
    setQ(""); setMsgs((m) => [...m, { who: "me", text: s }]);
    if (demo) { setMsgs((m) => [...m, { who: "argus", text: t("演示模式：接上后端后，我会按真实巡查结果回答。") }]); return; }
    setAsking(true);
    try {
      const r: any = await api.argusAsk(s);
      setMsgs((m) => [...m, { who: "argus", text: String(r?.answer || ""), cards: r?.cards || [] }]);
    } catch (e: any) { setMsgs((m) => [...m, { who: "argus", text: errText(e) }]); }
    finally { setAsking(false); }
  };
  const setStaffWatch = async (on: boolean) => {
    if (demo) { notify(t("演示模式下不会真的执行")); return; }
    if (busy) return;
    setBusy("staff");
    try {
      const r: any = await api.argusSettings(on, on); setAckOpen(false); await load();
      // 关掉时活跃度记录若不是这里打开的，后端回 note 说明它仍开着、在哪里关
      notify(r?.note ? td(String(r.note)) : on ? t("已开启员工异常值守") : t("已关闭员工异常值守"));
    }
    catch (e: any) { if (!e?.cancelled) notify(errText(e)); }
    finally { setBusy(""); }
  };
  const markDone = async (rid: string) => {
    if (busy) return;
    setBusy(`done:${rid}`);
    try { await api.argusRequestDone(rid); await load(); notify(t("已标为已处理")); }
    catch (e: any) { if (!e?.cancelled) notify(errText(e)); }
    finally { setBusy(""); }
  };
  const openTimeline = async (key: string) => {
    if (egOpen === key) { setEgOpen(""); return; }
    setEgOpen(key); setEgLine([]);
    try { const r: any = await api.argusEgressTimeline(key, 30); setEgLine(r?.days || []); } catch { setEgLine([]); }
  };

  const cats: Cat[] = ov?.categories || [];
  const open: Finding[] = (ov?.open || []).filter((o: Finding) => o.severity !== "info");
  const ovOk = ovState === "ok";
  const retry = () => { if (!demo) { setOvState("loading"); void load(); } };
  // 总览没读到时各块都说同一句（不能显示成「正常」「没有问题」）
  const ovNote = ovState === "loading" ? <>{[0, 1].map((i) => <QsSkelRow key={i} i={i} />)}</>
    : ovState === "old" ? <div className="qs-note">{t("需要升级服务端后才能使用安全值守")}</div>
    : <LoadFail msg={ovErr || t("暂时读不到巡查结果，请稍后再试")} onRetry={retry} color="var(--qs-warn)" />;
  const locked = !!lock?.locked;
  const staffOn = !!ov?.settings?.staff_watch;

  const cardView = (c: Card) => (
    <div key={c.id} className="qs-in" style={{ border: "1px solid var(--qs-line, #ebe9f1)", borderRadius: 14, padding: "12px 14px", margin: "8px 0", background: "#fff" }}>
      <div style={{ fontWeight: 600, fontSize: 14 }}>{td(c.title)}</div>
      {(c.lines || []).map((ln, i) => <div key={i} style={{ fontSize: 13, color: "var(--qs-ink2)", marginTop: 4 }}>{td(ln)}</div>)}
      <div style={{ display: "flex", gap: 8, marginTop: 10 }}>
        <QsBtn kind="pri" sm disabled={!!busy} onClick={() => confirmCard(c)}>{busy === c.id ? t("执行中…") : t("确认")}</QsBtn>
        <QsBtn sm disabled={busy === c.id} onClick={() => cancelCard(c)}>{t("取消")}</QsBtn>
        <span style={{ fontSize: 12, color: "var(--qs-ink3)", alignSelf: "center" }}>{t("确认时会再验一次身份")}</span>
      </div>
    </div>
  );

  return (
    <div className={`qs qs-page${narrow ? " qs-one" : ""}`}>
      <section className="qs-hero qs-in" aria-label={t("安全值守")}>
        <div className="qs-hero-main" style={{ alignItems: "center" }}>
          <AgentPixel agent="Argus" size={52} />
          <div style={{ minWidth: 0 }}>
            <div style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
              <span className="qs-hero-tt">{t("Argus · 安全值守")}</span>
              {locked && <QsPill tone="bad">{t("已紧急锁定")}</QsPill>}
            </div>
            <div className="qs-hero-sub">{t("按固定规则巡查账号、隐私、攻击、系统运行、价格红线和对外授权；有问题只告诉老板，恢复了说一句。巡查不扣积分。")}</div>
          </div>
        </div>
        <div className="qs-hero-side" style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
          <QsAi on={busy === "recheck"}><QsBtn icon="refresh" disabled={!!busy} onClick={recheck}>{t("立即巡查")}</QsBtn></QsAi>
          <QsBtn kind="pri" icon="report" disabled={!!busy} onClick={() => download("report")}>{t("下载体检报告")}</QsBtn>
        </div>
      </section>

      {!!cards.length && <QsCard title={t("待确认")} sub={t("点确认才会执行")}>{cards.map(cardView)}</QsCard>}

      <div className="qs-cols">
        <div className="qs-stack">
          <QsCard title={t("各类状况")} sub={!ovOk ? "" : ov?.last_round ? `${t("最近一次巡查")} ${hm(toDate(ov.last_round))}` : t("还没跑过")}>
            {!ovOk ? ovNote : <div style={{ display: "grid", gridTemplateColumns: narrow ? "repeat(2, minmax(0, 1fr))" : "repeat(4, minmax(0, 1fr))", gap: 10, padding: "4px 0 6px" }}>
              {cats.map((c) => (
                <div key={c.key} className="qs-in" style={{ border: "1px solid var(--qs-line, #ebe9f1)", borderRadius: 14, padding: "12px 14px" }}>
                  <div style={{ display: "flex", alignItems: "center", gap: 6 }}><QsDot state={CAT_STATE[c.status] || "na"} /><span style={{ fontSize: 13.5, fontWeight: 600 }}>{t(c.label)}</span></div>
                  <div style={{ fontSize: 12.5, color: "var(--qs-ink3)", marginTop: 4 }}>{t(CAT_TEXT[c.status] || "")}{c.open ? ` · ${c.open}` : ""}</div>
                </div>
              ))}
            </div>}
          </QsCard>

          <QsCard title={t("还没处理的问题")} sub={ovOk && open.length ? String(open.length) : ""}>
            {!ovOk ? (ovState === "loading" ? <QsSkelRow i={0} /> : <div className="qs-note">{t("巡查结果读到后才能列出。")}</div>)
              : !open.length ? <div className="qs-note">{t("目前没有需要处理的问题。")}</div>
              : open.map((o, i) => (
                <QsRow key={o.key} i={i} first={i === 0} lead={<QsDot state={o.severity === "high" ? "bad" : o.severity === "medium" ? "wait" : "off"} />}
                  title={td(o.title)} desc={tdSeg(o.detail)}
                  right={<QsPill tone={(SEV[o.severity] || SEV.low)[1]}>{t((SEV[o.severity] || SEV.low)[0])}</QsPill>} />
              ))}
          </QsCard>

          <QsCard title={t("和 Argus 说")} sub={t("只读查证后回答，按积分扣在本企业，积分明细写「安全值守」")}>
            <div style={{ display: "flex", flexDirection: "column", gap: 8, padding: "4px 0" }}>
              {!msgs.length && <div className="qs-note">{t("可以问：现在安全吗、最近有没有异常登录、数据都去了哪里。要锁定或踢人下线也可以直接说，我会发确认卡。")}</div>}
              {msgs.map((m, i) => (
                <div key={i} style={{ alignSelf: m.who === "me" ? "flex-end" : "flex-start", maxWidth: "92%" }}>
                  <div style={{ fontSize: 13.5, lineHeight: 1.6, whiteSpace: "pre-wrap", padding: "8px 12px", borderRadius: 12,
                    background: m.who === "me" ? "#f2edfc" : "#f7f6fa" }}>{m.who === "me" ? m.text : td(m.text)}</div>
                  {(m.cards || []).map(cardView)}
                </div>
              ))}
            </div>
            <div style={{ display: "flex", gap: 8, padding: "10px 0 4px" }}>
              <input className="qs-input" style={{ flex: 1, minWidth: 0 }} value={q} maxLength={500} placeholder={t("问 Argus 一个安全或隐私问题")}
                aria-label={t("问 Argus 一个安全或隐私问题")} onChange={(e) => setQ(e.target.value)}
                onKeyDown={(e) => { if (e.key === "Enter" && !(e.nativeEvent as any).isComposing && (e.nativeEvent as any).keyCode !== 229) ask(); }} />
              <QsAi on={asking}><QsBtn kind="pri" onClick={ask} disabled={!q.trim() || asking}>{asking ? t("查证中…") : t("发送")}</QsBtn></QsAi>
            </div>
            <AiNote color="var(--qs-ink3)" style={{ textAlign: "left", padding: "0 0 4px" }} />
          </QsCard>

          <QsCard title={t("数据去向")} sub={t("数据离开本服务器去了哪里、做了什么保护")}
            action={<QsBtn sm icon="download" disabled={!!busy} onClick={() => download("egress")}>{t("导出")}</QsBtn>}>
            <div style={{ padding: "4px 0 8px" }}>
              <SegSlide size="sm" value={egDays} label={t("时间范围")} options={[["7", t("过去 7 天")], ["30", t("过去 30 天")]]} onChange={setEgDays} />
            </div>
            {!eg ? <div className="qs-note">{demo ? t("接上后端后显示真实的数据去向。") : bad.egress ? t("暂时读不到数据去向，请稍后再试。") : t("暂时统计不到数据去向。")}</div> : (<>
              <div style={{ display: "grid", gridTemplateColumns: "repeat(3, minmax(0, 1fr))", gap: 10, padding: "4px 0 10px" }}>
                <QsStat value={eg.summary?.left_times ?? 0} label={t("有记录的离开次数")} />
                <QsStat value={eg.summary?.destinations ?? 0} label={t("去了几个地方")} />
                <QsStat value={eg.summary?.deidentified_share != null ? `${Math.round(Number(eg.summary.deidentified_share) * 100)}%` : "—"} label={t("先去掉个人信息的占比")} />
              </div>
              {(eg.destinations || []).map((d: any, i: number) => (
                <QsRow key={d.key} i={i} first={i === 0} go onClick={() => openTimeline(d.key)}
                  lead={<span className="qs-glyph"><QsIcon name="globe" /></span>} title={td(d.name)}
                  desc={[...(d.categories || []).map((x: string) => td(x))].join(" · ")}
                  why={(d.protections || []).map((x: string) => td(x)).join("；")}
                  right={<span style={{ fontSize: 13, fontVariantNumeric: "tabular-nums" }}>{d.count == null ? t("没有单独记录") : `${tn(d.count, "次")}`}</span>}>
                  {egOpen === d.key && (
                    <div style={{ display: "flex", alignItems: "flex-end", gap: 2, height: 40, marginTop: 8 }} aria-label={t("按天时间线")}>
                      {egLine.map((p) => {
                        const mx = Math.max(1, ...egLine.map((x) => Number(x.count) || 0));
                        return <span key={p.day} style={{ width: 4, height: Math.max(2, Math.round(36 * (Number(p.count) || 0) / mx)), background: "#6d28d9", opacity: p.count ? 0.85 : 0.18 }} />;
                      })}
                      {!egLine.length && <span style={{ fontSize: 12, color: "var(--qs-ink3)" }}>{t("这个去向没有按天的记录")}</span>}
                    </div>
                  )}
                </QsRow>
              ))}
              {!!(eg.by_category || []).length && <div style={{ marginTop: 10 }}>
                <div style={{ fontSize: 13, fontWeight: 600, margin: "6px 0" }}>{t("按数据类别")}</div>
                {(eg.by_category || []).map((c: any) => (
                  <div key={c.category} style={{ fontSize: 13, color: "var(--qs-ink2)", padding: "3px 0" }}>
                    <b style={{ fontWeight: 600, color: "var(--qs-ink)" }}>{td(c.category)}</b>：{(c.destinations || []).map((x: string) => td(x)).join("、")}
                  </div>))}
              </div>}
              {!!(eg.never_left || []).length && <div style={{ marginTop: 10 }}>
                <div style={{ fontSize: 13, fontWeight: 600, margin: "6px 0" }}>{t("从未离开本服务器")}</div>
                {(eg.never_left || []).map((x: string) => <div key={x} style={{ fontSize: 13, color: "var(--qs-ink2)", padding: "3px 0" }}>· {td(x)}</div>)}
              </div>}
            </>)}
          </QsCard>

          <ComputeRuns demo={demo} notify={notify} />
        </div>

        <div className="qs-stack">
          <QsCard title={t("紧急锁定")} sub={locked ? `${t("锁定于")} ${hm(toDate(lock?.since))}` : t("出事时一键停掉对外服务")}>
            <div className="qs-note">{t("锁定后：对外客服与海外公开通道暂停、除老板以外所有人退出登录、自动对外发送与数据导出暂停；员工在飞书、企业微信里找 AI 同事会收到「系统已临时锁定，请联系老板」。老板不受影响。解锁只能在这里。")}</div>
            <div style={{ display: "flex", gap: 8, padding: "10px 0 4px" }}>
              {locked ? <QsBtn kind="pri" icon="lock" disabled={!!busy} onClick={() => propose("unlock")}>{t("解除锁定")}</QsBtn>
                : <QsBtn kind="danger" icon="lock" disabled={!!busy} onClick={() => propose("lock")}>{t("全部锁住")}</QsBtn>}
            </div>
          </QsCard>

          <QsCard title={t("登录与设备")} sub={t("丢了手机或要让某人下线：只影响那一个人或那一台设备")}>
            {!devices.length ? (bad.devices ? <LoadFail msg={t("暂时读不到登录与设备，请稍后再试")} onRetry={retry} color="var(--qs-warn)" />
              : <div className="qs-note">{demo ? t("接上后端后显示员工的登录和设备。") : t("暂时没有登录记录。")}</div>)
              : devices.map((m: any, i: number) => (
                <QsRow key={m.user_id} i={i} first={i === 0} lead={<span className="qs-glyph"><QsIcon name="users" /></span>}
                  title={<>{td(m.name)}{m.me ? <span style={{ fontSize: 12, color: "var(--qs-ink3)", marginLeft: 6 }}>{t("（你）")}</span> : null}</>}
                  desc={`${t(m.role_cn || "")} · ${m.sessions || 0} ${t("个登录")}`}
                  right={m.kickable ? <QsBtn sm disabled={!!busy} onClick={() => propose("kick", { target_uid: m.user_id })}>{t("踢下线")}</QsBtn> : null}>
                  {(m.devices || []).filter((d: any) => d.removable).map((d: any) => (
                    <div key={d.id} style={{ display: "flex", alignItems: "center", gap: 8, fontSize: 12.5, color: "var(--qs-ink2)", marginTop: 6 }}>
                      <span style={{ flex: 1, minWidth: 0 }}>{td(d.label)}{d.platform ? ` · ${d.platform}` : ""}</span>
                      <QsBtn sm disabled={!!busy} onClick={() => propose("kick", { device_id: d.id })}>{t("移除这台设备")}</QsBtn>
                    </div>
                  ))}
                </QsRow>
              ))}
          </QsCard>

          <QsCard title={t("个人信息")} sub={t("客户的请求、到期该清理的、公开分享与凭证")}>
            {(pv?.requests || []).filter((r: any) => r.status !== "done").map((r: any, i: number) => (
              <QsRow key={r.id} i={i} first={i === 0} lead={<QsDot state={r.days_left != null && r.days_left <= 3 ? "bad" : "wait"} />}
                title={`${td(r.channel_label || r.channel)} · ${td(r.type_label || r.type)}`}
                desc={`${t("期限")} ${r.due || ""}${r.contact ? ` · ${r.contact}` : ""}`}
                right={<QsBtn sm disabled={!!busy} onClick={() => markDone(String(r.id))}>{t("标为已处理")}</QsBtn>} />
            ))}
            {Object.entries(pv?.retention || {}).filter(([, v]: any) => Number(v?.count) > 0).map(([k, v]: any) => (
              <QsRow key={k} lead={<QsDot state="off" />} title={td(v.label || k)} desc={`${v.count} ${t("条超过保存期")}（${tn(v.days, "天")}）`}
                right={<QsBtn sm kind="danger" disabled={!!busy} onClick={() => propose("purge", { kind: k })}>{t("一键删除")}</QsBtn>} />
            ))}
            {pv?.share?.missing_scope && <div className="qs-note">{td(String(pv.share.missing_scope))}</div>}
            {(pv?.share?.public_docs || []).map((d: any, i: number) => (
              <QsRow key={`s${i}`} lead={<QsDot state="bad" />} title={t("有飞书文档对互联网公开")} desc={`${td(d.source || "")} · …${d.token_tail || ""}`} />
            ))}
            {(pv?.keys || []).filter((k: any) => k.overdue).map((k: any) => (
              <QsRow key={k.id} lead={<QsDot state="wait" />} title={td(k.label)} desc={`${t("已用")} ${tn(k.age_days, "天")}`} />
            ))}
            {pv?.backup_verify?.ran && <QsRow lead={<QsDot state={pv.backup_verify.ok ? "ok" : "bad"} />} title={t("备份试恢复")}
              desc={pv.backup_verify.ok ? t("最近一次试恢复通过") : td(pv.backup_verify.reason || t("最近一次试恢复没通过"))} />}
            {!pv && (bad.privacy ? <LoadFail msg={t("暂时读不到个人信息相关的情况，请稍后再试")} onRetry={retry} color="var(--qs-warn)" />
              : <div className="qs-note">{demo ? t("接上后端后显示个人信息相关的情况。") : t("暂时查不到。")}</div>)}
          </QsCard>

          <QsCard title={t("员工异常")} sub={!ovOk ? "" : staffOn ? t("已开启") : t("默认关")}
            action={ovOk ? <QsSwitch on={staffOn} label={t("员工异常值守")} disabled={!!busy} onChange={() => (staffOn ? setStaffWatch(false) : setAckOpen(true))} /> : undefined}>
            <div className="qs-note">{t("开启后会提醒深夜大量查看客户资料、短时间大量导出等异常。只记次数和时间，不记聊天内容。")}</div>
            {!staffOn && !!ov?.settings?.activity_log && (
              <div className="qs-note">{t("员工活跃度记录仍开着（不是这里打开的），可以在「员工与权限」的功能开关里关闭。")}</div>
            )}
            {ackOpen && !staffOn && (
              <div className="qs-in" style={{ border: "1px solid var(--qs-line, #ebe9f1)", borderRadius: 14, padding: "12px 14px", marginTop: 8 }}>
                <div style={{ fontSize: 13.5 }}>{td(ov?.staff_watch_notice || "按法律要求，开启前需要告知员工。")}</div>
                <div style={{ display: "flex", gap: 8, marginTop: 10 }}>
                  <QsBtn kind="pri" sm disabled={!!busy} onClick={() => setStaffWatch(true)}>{busy === "staff" ? t("开启中…") : t("我已告知员工，开启")}</QsBtn>
                  <QsBtn sm disabled={busy === "staff"} onClick={() => setAckOpen(false)}>{t("取消")}</QsBtn>
                </div>
              </div>
            )}
          </QsCard>

          <QsCard title={t("最近 30 天")} sub={t("发现与恢复的记录")}>
            {!feed.length ? (bad.feed ? <LoadFail msg={t("暂时读不到最近的记录，请稍后再试")} onRetry={retry} color="var(--qs-warn)" />
              : <div className="qs-note">{t("最近 30 天没有记录。")}</div>)
              : groupByDay(feed.slice(0, 80), (f) => f.ts || null).map((g) => (
                <section key={g.key}>
                  <QsDay label={g.label} n={g.rows.length} />
                  {g.rows.map((f, i) => (
                    <QsRow key={`${f.key}${f.ts}`} i={i} first={i === 0} title={td(f.title)}
                      desc={`${hm(toDate(f.ts))} · ${t(TYPE_TEXT[f.type || ""] || "")}`} />
                  ))}
                </section>
              ))}
          </QsCard>
        </div>
      </div>
    </div>
  );
}
