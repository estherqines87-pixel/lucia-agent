// C6-1 / C6-5 / C6-8 自动化分级——2.0 外壳「员工与权限」里的「自动化分级」（只老板）。三块：① 每个 AI 会自动做的动作的级
// 别（全自动 / 自动办 · 事后可撤销 / 一键审批）——只能调得更严，平台底线（动钱 / 改价 / 合同 /对外承诺 / 受管制品）永远
// 一键审批、调不动；② 风控大额审批线——只能调低（最多到默认值）；③ 熔断——每类自动操作每小时 / 每天上限（只能调小）+ 暂停
// 了在这里一键恢复；紧急锁定期间全部暂停（顶上横幅）。写操作后端只老板 + 再验身（api 层 withReauth）。读不到分三态：404
// ＝需要升级服务端 / 其它＝LoadFail / 读到才显示。
import { useEffect, useState } from "react";
import { api } from "./api";
import { uiConfirm } from "./confirm";
import { t, td, tf } from "./i18n";
import { curText, moneySym, stripMoney, useCurrency } from "./money";   // E4-2 企业本币：大额审批线的符号跟本币（人民币 = 改前「¥」）
import { LoadFail, loadErrMsg } from "./panelState";

const LEVELS: Array<[string, string]> = [["low", "全自动"], ["medium", "自动办 · 事后可撤销"], ["high", "一键审批"]];
const RANK: Record<string, number> = { low: 0, medium: 1, high: 2 };

export default function AutomationPanel({ T, dark, demo, Section, ping }: {
  T: any; dark: boolean; demo: boolean; Section: any; ping: (m: string) => void;
}) {
  useCurrency();
  const [data, setData] = useState<any>(null);
  const [outdated, setOutdated] = useState(false);
  const [fail, setFail] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [line, setLine] = useState<string | null>(null);
  const [caps, setCaps] = useState<Record<string, string>>({});

  const load = () => {
    if (demo) return;
    setFail(null);
    api.govOverview().then((r: any) => { setData(r); setOutdated(false); setLine(null); setCaps({}); })
      .catch((e: any) => { if (e?.status === 404) setOutdated(true); else setFail(loadErrMsg(e)); setData(null); });
  };
  useEffect(load, [demo]);
  const run = async (fn: () => Promise<any>, ok = "已保存") => {
    if (busy) return;
    if (demo) { ping(t("演示模式下不会真的执行")); return; }
    setBusy(true);
    try { await fn(); ping(t(ok)); load(); }
    catch (e: any) { if (!e?.cancelled) { ping(td(e?.detail || "") || t("保存失败，请重试")); if (e?.status === 409 || e?.status === 404) load(); } }
    finally { setBusy(false); }
  };
  const num = (s: string): number | null => {
    const v = Number(stripMoney(s));   // E4-2：输入里带的任何本币符号 / 代码都剥掉（原来只认「¥」）
    return s.trim() !== "" && Number.isFinite(v) && v >= 0 ? v : null;
  };
  const input = { width: 110, height: 28, borderRadius: 8, border: `1px solid ${dark ? "rgba(255,255,255,.2)" : "#dcd8e6"}`,
    padding: "0 8px", fontSize: 12.5, background: "transparent", color: T.body, fontFamily: "inherit" } as const;
  const sel = { ...input, width: "auto", minWidth: 150 } as const;
  const muted = { fontSize: 12, color: T.ink3 } as const;
  const link = (label: string, fn: () => void) => (
    <button type="button" className={dark ? undefined : "qk-link"} onClick={fn} disabled={busy}
      style={{ fontSize: 12, color: T.acc, cursor: busy ? "default" : "pointer", background: "none", border: "none", padding: 0, fontFamily: "inherit" }}>{t(label)}</button>
  );
  const head = (s: string) => <div style={{ fontSize: 13.5, fontWeight: 600, padding: "14px 4px 6px" }}>{t(s)}</div>;
  const rl = data?.risk_line;
  const lineVal = line !== null ? line : rl ? String(rl.line) : "";

  return (
    <Section title={t("自动化分级")} extra={<span style={{ fontSize: 12.5, color: T.ink3 }}>{t("只能调得更严")}</span>}>
      <div style={{ fontSize: 12.5, color: T.ink3, padding: "0 4px 8px" }}>
        {t("默认全自动、例外才找人：低风险的事 AI 自己办完，中风险的自动办但事后留痕、30 天内可一键撤销，涉及钱、价格、合同和对外承诺的一律一键审批。")}
        {" "}{t("企业只能把某件事调得更严；平台底线谁都调不松。")}
      </div>
      {outdated ? <div style={{ fontSize: 13.5, color: "#b45309", padding: "8px 4px" }}>{t("需要升级服务端后才能设置自动化分级")}</div>
        : fail !== null ? <LoadFail msg={fail} onRetry={load} />
        : !data ? <div style={{ fontSize: 13.5, color: T.ink3, padding: "8px 4px" }}>{demo ? t("演示模式 · 登录后可用") : t("正在载入…")}</div>
        : (<>
          {data.locked && <div role="alert" style={{ fontSize: 12.5, color: "#b45309", padding: "0 4px 8px" }}>{t("紧急锁定中：所有自动操作都已暂停，解除锁定后恢复。")}</div>}
          {data.actions?.enabled === false && <div style={{ fontSize: 12.5, color: "#b45309", padding: "0 4px 8px" }}>{t("自动化分级的总闸现在关着——这里的调整与熔断暂时不生效（平台底线照旧）")}</div>}
          {head("大额审批线")}
          <div data-risk-line style={{ display: "flex", alignItems: "center", gap: 10, padding: "0 4px", flexWrap: "wrap" }}>
            <span style={{ fontSize: 13 }}>{moneySym()}</span>
            <input value={lineVal} onChange={(e) => setLine(e.target.value)} inputMode="decimal" aria-label={t("大额审批线")} style={input} />
            {line !== null && link("保存", () => {
              const v = num(line); if (v === null || v <= 0) { ping(t("请填一个大于 0 的金额")); return; }
              void run(() => api.govSetRiskLine(v));
            })}
            {rl?.custom && line === null && link("恢复默认", () => void run(() => api.govSetRiskLine(null)))}
            <span style={muted}>{curText(tf("只能调低（最多 ¥{x}）；达到这个金额的成交、合同、付款类请求要先过审批", { x: Number(rl?.max || 0).toLocaleString() }))}</span>
          </div>
          {head("自动动作的级别")}
          {(data.actions?.items || []).map((it: any, i: number) => (
            <div key={it.key} data-action-risk={it.key} style={{ display: "flex", alignItems: "center", gap: 10, padding: "8px 4px", borderTop: i ? T.rowLine : "none", flexWrap: "wrap" }}>
              <div style={{ flex: "1 1 220px", minWidth: 0 }}>
                <div style={{ fontSize: 13.5 }}>{td(it.name)}</div>
                <div style={muted}>{tf("平台默认：{x}", { x: t(LEVELS.find(([k]) => k === it.platform)?.[1] || "") })}{it.category_name ? ` · ${td(it.category_name)}` : ""}</div>
              </div>
              {it.adjustable ? (
                <select value={it.level} disabled={busy} aria-label={td(it.name)} style={sel}
                  onChange={(e) => { const v = e.target.value; void run(() => api.govSetActionRisk(it.key, v === it.platform ? null : v)); }}>
                  {LEVELS.filter(([k]) => RANK[k] >= RANK[it.platform]).map(([k, l]) => <option key={k} value={k}>{t(l)}</option>)}
                </select>
              ) : <span style={{ fontSize: 12.5, color: it.floor ? "#b45309" : T.ink3 }}>{it.floor ? t("平台底线 · 永远一键审批") : t(LEVELS.find(([k]) => k === it.level)?.[1] || "")}</span>}
            </div>
          ))}
          {head("熔断：每类自动操作的上限")}
          <div style={{ ...muted, padding: "0 4px 6px" }}>{t("到上限当小时 / 当天不再自动做；短时间内异常激增或连续失败会自动暂停这一类，并告诉老板。上限只能调小。")}</div>
          {(data.breaker?.items || []).map((b: any, i: number) => {
            const hv = caps[`h:${b.category}`] ?? String(b.per_hour);
            const dv = caps[`d:${b.category}`] ?? String(b.per_day);
            const dirty = caps[`h:${b.category}`] !== undefined || caps[`d:${b.category}`] !== undefined;
            return (
              <div key={b.category} data-breaker={b.category} style={{ display: "flex", alignItems: "center", gap: 10, padding: "8px 4px", borderTop: i ? T.rowLine : "none", flexWrap: "wrap" }}>
                <span style={{ flex: "1 1 120px", fontSize: 13.5 }}>{td(b.name)}</span>
                <span style={muted}>{t("每小时")}</span>
                <input value={hv} onChange={(e) => setCaps((c) => ({ ...c, [`h:${b.category}`]: e.target.value }))} inputMode="numeric" aria-label={t("每小时上限")} style={{ ...input, width: 70 }} />
                <span style={muted}>{t("每天")}</span>
                <input value={dv} onChange={(e) => setCaps((c) => ({ ...c, [`d:${b.category}`]: e.target.value }))} inputMode="numeric" aria-label={t("每天上限")} style={{ ...input, width: 80 }} />
                {dirty && link("保存", () => {
                  const h = num(hv); const d = num(dv);
                  if (h === null || d === null) { ping(t("上限要是不小于 0 的整数")); return; }
                  void run(() => api.govSetBreaker(b.category, h, d));
                })}
                <span style={muted}>{tf("平台上限 {x} / {y}", { x: String(b.platform_hour), y: String(b.platform_day) })}</span>
                {b.paused && <>
                  <span style={{ fontSize: 12, color: "#b45309" }}>{tf("已暂停：{x}", { x: td(b.paused_reason) })}</span>
                  {link("恢复", async () => {
                    if (!(await uiConfirm(t("确认没问题了吗？恢复后 AI 同事会继续自动做这一类事。")))) return;
                    void run(() => api.govResumeBreaker(b.category), "已恢复");
                  })}
                </>}
              </div>
            );
          })}
        </>)}
    </Section>
  );
}
