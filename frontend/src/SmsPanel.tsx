// 短信：「渠道与数据」页的「短信」页签（只 2.0 外壳）。只按已审核的模板发（国内短信规定）；发之前一定先打开确认卡（号码
// 数 / 模板 / 按样例填好的原文 / 退订名单跳过几个），原文里出现受管制品类和价格 → 不能发；碰到需要审批的内容 → 先提交审
// 批，老板批准后再点一次发送。营销短信与退订名单只有老板能用。读接口失败分三态。不用原生 prompt / confirm / alert。
import { useCallback, useEffect, useState, type CSSProperties } from "react";
import { b6Api } from "./api";
import { t, td, useLang } from "./i18n";
import { LoadFail, loadErrMsg } from "./panelState";
import { QsBtn, QsCard, QsPill, QsSkelRow } from "./SysUI";

const input: CSSProperties = { width: "100%", boxSizing: "border-box", height: 34, borderRadius: 10, border: "1px solid #ebe9f1", padding: "0 10px",
  fontSize: 13.5, fontFamily: "inherit", color: "#18171d", background: "#faf9fc" };
const area: CSSProperties = { ...input, height: 110, padding: "8px 10px", resize: "vertical", lineHeight: 1.6 };
const KIND: Record<string, string> = { notify: "通知短信", marketing: "营销短信" };
const FAIL: Record<string, string> = { auth: "凭证不对", template: "签名或模板没通过审核", limited: "被短信服务商限流", rejected: "号码无效或被拒收",
  network: "连不上短信服务商", other: "其它原因" };
const DEMO = { configured: true, enabled: true, sign_name: "Northfield Co.", optout_count: 3, can_marketing: true, marketing_hours_ok: true,
  templates: [{ code: "SMS_100001", kind: "notify", name: "发货通知", params: ["name", "order"], text: "${name}您好，您的订单${order}已发货。" }] };

export default function SmsPanel({ demo, isBoss, notify }: { demo?: boolean; isBoss?: boolean; notify: (m: string) => void }) {
  useLang();
  const [st, setSt] = useState<any>(demo ? DEMO : null);
  const [err, setErr] = useState<any>(null);
  const [code, setCode] = useState("");
  const [phones, setPhones] = useState("");
  const [params, setParams] = useState<Record<string, string>>({});
  const [card, setCard] = useState<any>(null);
  const [res, setRes] = useState<any>(null);
  const [busy, setBusy] = useState(false);
  const [opt, setOpt] = useState("");
  const load = useCallback(() => {
    if (demo) return;
    setErr(null);
    b6Api.smsStatus().then((r: any) => { setSt(r); setCode((c) => c || r?.templates?.[0]?.code || ""); }).catch((e: any) => setErr(e || {}));
  }, [demo]);
  useEffect(load, [load]);
  useEffect(() => { if (demo && !code) setCode(DEMO.templates[0].code); }, [demo, code]);
  const tpl = (st?.templates || []).find((x: any) => x.code === code);
  const body = () => ({ template_code: code, phones: phones.split(/[\s,，;；]+/).filter(Boolean), params });
  const run = async (fn: () => Promise<any>): Promise<any> => {
    if (demo) { notify(t("演示模式不会真的发出")); return null; }
    setBusy(true);
    try { return await fn(); }
    catch (e: any) { notify(loadErrMsg(e) ? td(loadErrMsg(e)) : t("没有成功，请稍后再试")); return null; }
    finally { setBusy(false); }
  };
  const preview = async () => { setRes(null); const c = await run(() => b6Api.smsPreview(body())); if (c) setCard(c); };
  const send = async () => {
    const r = await run(() => b6Api.smsSend({ ...body(), token: card.token }));
    if (!r) return;
    setRes(r); setCard(null);
    if (r.note) notify(td(r.note));
  };
  const optout = async (action: "add" | "remove") => {
    const r = await run(() => b6Api.smsOptout(opt, action));
    if (r) { notify(td(r.note || "")); setOpt(""); load(); }
  };

  if (err) return <QsCard title={t("短信")}>{err.status === 404
    ? <div style={{ color: "#c2410c", fontSize: 13.5 }}>{t("需要先升级服务端，才能在这里使用短信")}</div>
    : <LoadFail msg={loadErrMsg(err)} onRetry={load} />}</QsCard>;
  if (!st) return <QsCard title={t("短信")}><QsSkelRow i={0} /></QsCard>;
  if (!st.configured || !st.enabled) return (
    <QsCard title={t("短信")}>
      <div style={{ fontSize: 13.5, color: "#55535f", lineHeight: 1.7 }}>
        {!st.enabled ? t("短信渠道已被关闭（企业总开关）。老板可以对 Nova 或 Esther 说「打开短信渠道」重新打开。")
          : t("短信还没开通：国内短信要先在短信服务商那边备案签名、审核模板（营销模板要带退订方式），办好后由安装同事配好凭证和模板，这里就能用了。")}
      </div>
    </QsCard>
  );
  return (<>
    <QsCard title={t("短信")} sub={st.sign_name ? `【${st.sign_name}】` : ""}>
      {(st.templates || []).length === 0 ? <div style={{ fontSize: 13.5, color: "#8d8a99" }}>{t("还没有登记可用的短信模板")}</div> : (<>
        <div style={{ display: "flex", gap: 8, flexWrap: "wrap", marginBottom: 10 }}>
          {(st.templates || []).map((x: any) => (
            <QsBtn key={x.code} sm kind={x.code === code ? "pri" : undefined} onClick={() => { setCode(x.code); setParams({}); setCard(null); }}>
              {x.name} · {t(KIND[x.kind] || x.kind)}
            </QsBtn>
          ))}
        </div>
        {tpl && <div style={{ fontSize: 12.5, color: "#8d8a99", marginBottom: 8 }}>{t("模板样例")}：{tpl.text}</div>}
        {tpl?.kind === "marketing" && !st.marketing_hours_ok && <div style={{ color: "#c2410c", fontSize: 13, marginBottom: 8 }}>{t("营销短信只在早 8 点到晚 9 点之间发")}</div>}
        <div style={{ fontSize: 13, color: "#55535f", marginBottom: 4 }}>{t("手机号（每行一个，最多 200 个）")}</div>
        <textarea style={area} value={phones} onChange={(e) => { setPhones(e.target.value); setCard(null); }} />
        {(tpl?.params || []).map((k: string) => (
          <label key={k} style={{ display: "block", marginTop: 8 }}>
            <div style={{ fontSize: 13, color: "#55535f", marginBottom: 4 }}>{t("模板参数")} {k}</div>
            <input style={input} maxLength={35} value={params[k] || ""} onChange={(e) => { setParams({ ...params, [k]: e.target.value }); setCard(null); }} />
          </label>
        ))}
        {!card ? <div style={{ marginTop: 10 }}><QsBtn kind="pri" disabled={busy || !code || !phones.trim()} onClick={() => void preview()}>{t("打开确认卡")}</QsBtn></div> : (
          <div style={{ marginTop: 12, border: "1px solid #ebe9f1", borderRadius: 14, padding: "12px 14px" }}>
            <div style={{ fontWeight: 600, fontSize: 14, marginBottom: 6 }}>{t("确认卡：下面就是会发出去的内容")}</div>
            <div style={{ fontSize: 13, color: "#55535f" }}>{card.template?.name} · {t(KIND[card.template?.kind] || "")} · {t("号码数")} {card.count}
              {card.optout_skipped ? ` · ${t("退订名单跳过")} ${card.optout_skipped}` : ""}</div>
            <pre style={{ whiteSpace: "pre-wrap", fontFamily: "inherit", fontSize: 13.5, background: "#faf9fc", borderRadius: 12, padding: "10px 12px" }}>{card.text}</pre>
            {card.rx_blocked && <div style={{ color: "#c2410c", fontSize: 13 }}>{t("短信里出现了受管制品类和价格，不能发送")}</div>}
            {card.risk?.hit && !card.rx_blocked && <div style={{ color: "#c2410c", fontSize: 13 }}>{t("这批短信碰到了需要审批的内容，点发送会先提交审批，老板批准后才会发出")}：{td(card.risk.reason || "")}</div>}
            <div style={{ display: "flex", gap: 8, marginTop: 10 }}>
              <QsBtn kind="pri" disabled={busy || card.rx_blocked} onClick={() => void send()}>{card.risk?.hit ? t("提交审批") : t("确认发送")}</QsBtn>
              <QsBtn disabled={busy} onClick={() => setCard(null)}>{t("返回修改")}</QsBtn>
            </div>
          </div>
        )}
        {res?.status === "done" && (
          <div style={{ marginTop: 10, fontSize: 13.5 }}>
            <QsPill tone="ok">{t("已发出")} {res.sent}</QsPill>
            {res.skipped_optout ? <span style={{ marginLeft: 8 }}>{t("退订名单跳过")} {res.skipped_optout}</span> : null}
            {res.skipped_cap ? <span style={{ marginLeft: 8 }}>{t("超过当天上限跳过")} {res.skipped_cap}</span> : null}
            {Object.entries(res.failed || {}).map(([k, n]) => <span key={k} style={{ marginLeft: 8, color: "#c2410c" }}>{t(FAIL[k] || FAIL.other)} {String(n)}</span>)}
          </div>
        )}
      </>)}
    </QsCard>
    {isBoss && (
      <QsCard title={t("退订名单")} sub={st.optout_count != null ? `${st.optout_count}` : ""}>
        <div style={{ fontSize: 12.5, color: "#8d8a99", marginBottom: 8 }}>{t("名单里的号码不再收到营销短信（通知短信照常）；客户回复「R」「退订」会自动加进来。名单只存号码指纹，不存号码本身。")}</div>
        <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
          <input style={{ ...input, flex: "1 1 180px" }} placeholder={t("手机号")} value={opt} onChange={(e) => setOpt(e.target.value)} />
          <QsBtn disabled={busy || !opt.trim()} onClick={() => void optout("add")}>{t("加入退订")}</QsBtn>
          <QsBtn disabled={busy || !opt.trim()} onClick={() => void optout("remove")}>{t("移出退订")}</QsBtn>
        </div>
      </QsCard>
    )}
  </>);
}
