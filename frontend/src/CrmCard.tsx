// 系统页「CRM」一组（两个外壳共用组件·颜色走 qs 令牌）：HubSpot / Salesforce / Zoho CRM / Pipedrive /Dynamics 365 / 纷
// 享销客 / 销售易。没配凭证 = 「即将开放」（只显示胶囊与原因·没有按钮）；连上后显示数据截至、各类条数、同步失败原因、平
// 台改接口的提示，可「重新同步 / 暂停同步 / 同步记录 / 断开」。动作全确定性（绝不交给 AI）。读不到分三态：404 = 需要升
// 级服务端 / 其它 = LoadFail / 读到才显示。只老板能看（后端也只认老板）。
import { useCallback, useEffect, useRef, useState } from "react";
import { apiReq, useMyRole } from "./api";
import { uiConfirm } from "./confirm";
import { colon, t, td, useLang } from "./i18n";
import { LoadFail, loadErrMsg } from "./panelState";
import { QsBtn, QsCard, QsDot, QsGlyph, QsModal, QsPill, QsRow, QsSkelRow, QsX, mountOverlay } from "./SysUI";

type Prov = {
  key: string; name: string; method: "oauth" | "creds"; available: boolean; unavailable_reason: string; coming_soon: boolean;
  connection: any; reads: string[]; writes: string[]; fields?: Array<{ key: string; label: string; secret: boolean }>;
  needs_env?: boolean; sandbox_ok?: boolean;
};

const KIND_CN: Record<string, string> = { company: "客户", contact: "联系人", deal: "商机", activity: "跟进记录", task: "任务" };

export const crmApi = {
  list: () => apiReq("/api/dashboard/crm/connections", { retries: 0 }),
  start: (k: string, body: any) => apiReq(`/api/dashboard/crm/${k}/start`, { method: "POST", body }),
  progress: (k: string, session: string) => apiReq(`/api/dashboard/crm/${k}/progress`, { method: "POST", body: { session }, retries: 0 }),
  creds: (k: string, fields: Record<string, string>) => apiReq(`/api/dashboard/crm/${k}/credentials`, { method: "POST", body: { fields }, timeout: 30000 }),
  selftest: (k: string) => apiReq(`/api/dashboard/crm/${k}/selftest`, { method: "POST", timeout: 30000 }),
  sync: (k: string) => apiReq(`/api/dashboard/crm/${k}/sync`, { method: "POST" }),
  stop: (k: string) => apiReq(`/api/dashboard/crm/${k}/sync/stop`, { method: "POST" }),
  logs: (k: string) => apiReq(`/api/dashboard/crm/${k}/logs`, { retries: 0 }),
  disconnect: (k: string) => apiReq(`/api/dashboard/crm/${k}/disconnect`, { method: "POST", timeout: 30000 }),
};

function fmt(ts?: number): string {
  if (!ts) return "";
  const d = new Date(ts * 1000);
  const p = (n: number) => String(n).padStart(2, "0");
  return `${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
}

function openExternal(url: string): void {
  const d: any = (window as any).qkDesktop;
  if (d?.openExternal) { d.openExternal(url); return; }
  window.open(url, "_blank", "noopener,noreferrer");
}

/** 一家 CRM 的状态：ok 已连接正常 / bad 需要处理（授权失效 / 同步失败 / 平台改接口）/ off 没连 / wait 首次同步中。 */
export function crmState(p: Prov): "ok" | "bad" | "off" | "wait" {
  const c = p.connection;
  if (!c) return "off";
  if (c.status === "error" || c.api_notice || (c.last_sync && c.last_sync.ok === false && !["busy", "stopped", "rate"].includes(c.last_sync.kind))) return "bad";
  if (!c.data_as_of) return "wait";
  return "ok";
}

function why(p: Prov): string {
  const c = p.connection;
  if (!c) return "";
  if (c.status === "error") return t("授权已失效，请重新连接");
  if (c.api_notice) return `${t("对方接口有变化")}${colon()}${td(String(c.api_notice.detail || ""))}`;
  const ls = c.last_sync;
  if (ls && ls.ok === false && ls.kind_cn) return `${t("上次同步没成")}${colon()}${td(ls.kind_cn)}`;
  return "";
}

function desc(p: Prov): string {
  const c = p.connection;
  if (!c) return p.unavailable_reason ? td(p.unavailable_reason) : t("未连接");
  // 授权失效时不再写「已连接」（原来同一行并列「已连接」和「授权已失效，请重新连接」）
  const parts = [`${t(c.status === "error" ? "连接过，现在授权已失效" : "已连接")}${c.label ? ` · ${c.label}` : ""}`];
  if (c.data_as_of) parts.push(`${t("数据截至")} ${fmt(c.data_as_of)}`);
  else parts.push(c.last_sync?.kind === "stopped" ? t("同步已暂停") : t("首次同步进行中"));
  const n = c.counts || {};
  const cnt = Object.keys(KIND_CN).filter((k) => n[k]).map((k) => `${t(KIND_CN[k])} ${n[k]}`).join(" · ");
  if (cnt) parts.push(cnt);
  return parts.join(" · ");
}

export default function CrmCard({ demo }: { demo?: boolean }) {
  useLang();
  const role = useMyRole();
  const [rows, setRows] = useState<Prov[]>([]);
  const [ls, setLs] = useState<"loading" | "ok" | "old" | "err">(demo ? "ok" : "loading");
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState("");
  const load = useCallback(async () => {
    if (demo) { setRows([]); setLs("ok"); return; }
    try { const r = await crmApi.list(); setRows(r?.providers || []); setLs("ok"); }
    catch (e: any) { setLs(e?.status === 404 ? "old" : "err"); setErr(loadErrMsg(e)); }
  }, [demo]);
  useEffect(() => { if (role === "boss") load(); }, [load, role]);
  if (role !== "boss") return null;
  const open = (p: Prov) => {
    setBusy(p.key);
    mountOverlay((close) => <CrmPanel p={p} onClose={() => { close(); setBusy(""); load(); }} />);
  };
  const on = rows.filter((r) => r.connection).length;
  const bad = rows.filter((r) => crmState(r) === "bad").length;
  const act = (p: Prov) => {
    if (p.connection) return <QsBtn sm onClick={() => open(p)}>{t("设置")}</QsBtn>;
    if (p.coming_soon) return <QsPill tone="off">{t("即将开放")}</QsPill>;
    if (!p.available) return null;
    return <QsBtn sm icon="plug" onClick={() => open(p)}>{t("连接")}</QsBtn>;
  };
  return (
    <QsCard title="CRM" sub={ls === "ok" && rows.length ? `${on}/${rows.length} ${t("已连接")}${bad ? ` · ${bad} ${t("项需要处理")}` : ""}` : undefined}>
      <div className="qs-row-desc" style={{ padding: "2px 0 4px" }}>{t("连上公司在用的 CRM 后，AI 同事能查客户、商机和跟进；跟进记录和商机修改要你点确认才会写回 CRM。")}</div>
      {ls === "loading" ? [0, 1].map((i) => <QsSkelRow key={i} i={i} />)
        : ls === "old" ? <div className="qs-note">{t("需要升级服务端后才能连接 CRM")}</div>
        : ls === "err" ? <LoadFail msg={err} onRetry={() => { setLs("loading"); void load(); }} color="var(--qs-warn)" />
        : !rows.length ? <div className="qs-note">{demo ? t("演示模式下不显示 CRM 连接") : t("服务端这次没有返回 CRM 列表")}</div>
        : rows.map((p, i) => {
          const st = crmState(p);
          return <QsRow key={p.key} i={i} first={i === 0} lead={<QsGlyph name="globe" busy={busy === p.key} />}
            title={<>{td(p.name)}{p.connection && <QsDot state={st === "wait" ? "wait" : st} live={st === "ok"} />}</>}
            desc={desc(p)} why={st === "bad" ? why(p) : null} right={act(p)} />;
        })}
      <div style={{ height: 6 }} />
    </QsCard>
  );
}

// ── 一家的连接 / 设置面板（浮层）─────────────────────────────────────────────────
function CrmPanel({ p, onClose }: { p: Prov; onClose: () => void }) {
  useLang();
  const [conn, setConn] = useState<any>(p.connection);
  const [msg, setMsg] = useState("");
  const [busy, setBusy] = useState(false);
  const [env, setEnv] = useState("");
  const [sandbox, setSandbox] = useState(false);
  const [vals, setVals] = useState<Record<string, string>>({});
  const [logs, setLogs] = useState<any[] | null>(null);
  const [logErr, setLogErr] = useState("");
  const alive = useRef(true);
  useEffect(() => () => { alive.current = false; }, []);
  const refresh = async () => {
    try { const r = await crmApi.list(); const me = (r?.providers || []).find((x: Prov) => x.key === p.key); if (alive.current) setConn(me?.connection || null); }
    catch { /* 面板里刷新失败不打断：按钮结果已经如实显示 */ }
  };
  const loadLogs = async () => {
    setLogErr("");
    try { const r = await crmApi.logs(p.key); if (alive.current) setLogs(r?.logs || []); }
    catch (e: any) { if (alive.current) { setLogs(null); setLogErr(e?.status === 404 ? t("需要升级服务端后才能查看同步记录") : (loadErrMsg(e) || t("暂时读不到，请稍后再试"))); } }
  };
  useEffect(() => { if (p.connection) void loadLogs(); /* eslint-disable-next-line react-hooks/exhaustive-deps */ }, []);
  const run = async (fn: () => Promise<any>, ok: (r: any) => string) => {
    setBusy(true); setMsg("");
    try { const r = await fn(); if (alive.current) setMsg(ok(r)); await refresh(); }
    catch (e: any) { if (alive.current) setMsg(td(String(e?.detail || "")) || t("这次没办成，请稍后再试")); }
    finally { if (alive.current) setBusy(false); }
  };
  const connectOauth = async () => {
    if (p.needs_env && !env.trim()) { setMsg(t("请先填写 Dynamics 365 的环境地址")); return; }
    setBusy(true); setMsg("");
    try {
      const r = await crmApi.start(p.key, { lang: undefined, env_url: p.needs_env ? env.trim() : undefined, login: sandbox ? "sandbox" : undefined });
      openExternal(r.launch_url);
      setMsg(t("已打开官方授权页，授权完成后这里会自动更新"));
      const until = Date.now() + 15 * 60 * 1000;
      while (alive.current && Date.now() < until) {
        await new Promise((res) => setTimeout(res, 2500));
        if (!alive.current) return;
        let d: any;
        try { d = await crmApi.progress(p.key, r.session); } catch (e: any) { setMsg(td(String(e?.detail || "")) || t("授权会话不存在或已过期，请重新开始")); break; }
        if (d?.status === "done") { setMsg(d.check?.ok ? t("已连接，首次同步已在后台开始") : t("已连接，但自检没通过，请点「检查连接」")); await refresh(); break; }
        if (d?.status === "failed") { setMsg(`${t("没连上")}${colon()}${td(String(d.reason || ""))}`); break; }
      }
    } catch (e: any) { if (alive.current) setMsg(td(String(e?.detail || "")) || t("暂时连不上服务商中心，请稍后再试")); }
    finally { if (alive.current) setBusy(false); }
  };
  const disconnect = async () => {
    if (!(await uiConfirm(t("断开后本机会删除这家 CRM 的令牌和同步来的数据，AI 同事不再能查或写。确定断开？")))) return;
    await run(() => crmApi.disconnect(p.key), (r) => td(String(r?.note || "")) || t("已断开"));
  };
  const st = { display: "block", width: "100%", boxSizing: "border-box" as const, height: 34, borderRadius: 10, border: "1px solid var(--qs-line, #e3e0ea)",
    padding: "0 10px", fontSize: 13.5, fontFamily: "inherit", background: "#fff", color: "var(--qs-ink, #1a1920)", margin: "4px 0 10px" };
  return (
    <QsModal onClose={onClose} width={520} label={p.name} top={<div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
      <div style={{ fontSize: 16, fontWeight: 600 }}>{td(p.name)}</div><QsX onClick={onClose} /></div>}>
      <div style={{ fontSize: 13.5, lineHeight: 1.6, color: "var(--qs-ink2, #4a4757)", margin: "8px 0 12px" }}>
        {t("能读")}{colon()}{p.reads.map((k) => t(KIND_CN[k] || k)).join("、")}
        {p.writes.length ? ` · ${t("点确认后能写")}${colon()}${t("跟进记录")}、${t("任务")}、${t("商机")}` : ` · ${t("只读")}`}
      </div>
      {!conn && p.method === "oauth" && <>
        {p.needs_env && <label style={{ fontSize: 13 }}>{t("环境地址（如 https://你的组织名.crm.dynamics.com）")}
          <input style={st} value={env} onChange={(e) => setEnv(e.target.value)} placeholder="https://contoso.crm.dynamics.com" /></label>}
        {p.sandbox_ok && <label style={{ display: "flex", gap: 8, alignItems: "center", fontSize: 13, margin: "0 0 10px" }}>
          <input type="checkbox" checked={sandbox} onChange={(e) => setSandbox(e.target.checked)} />{t("连接沙箱环境（测试用）")}</label>}
        <QsBtn kind="pri" icon="external" disabled={busy} onClick={connectOauth}>{t("前往官方授权")}</QsBtn>
      </>}
      {!conn && p.method === "creds" && <>
        <div style={{ fontSize: 12.5, color: "var(--qs-ink3, #8a8696)", marginBottom: 8 }}>{t("在你们自己的 CRM 后台建一个自建应用，把下面几项填进来；只加密保存在这台机器上，不经过服务商。")}</div>
        {(p.fields || []).map((f) => <label key={f.key} style={{ fontSize: 13 }}>{t(f.label)}
          <input style={st} type={f.secret ? "password" : "text"} autoComplete="off" value={vals[f.key] || ""}
            onChange={(e) => setVals({ ...vals, [f.key]: e.target.value })} /></label>)}
        <QsBtn kind="pri" disabled={busy} onClick={() => run(() => crmApi.creds(p.key, vals), (r) => r?.check?.ok ? t("已连接，首次同步已在后台开始") : t("已连接，但自检没通过，请点「检查连接」"))}>{t("保存并连接")}</QsBtn>
      </>}
      {conn && <>
        <div style={{ fontSize: 13.5, lineHeight: 1.7 }}>
          <div>{`${t("已连接")}${conn.label ? ` · ${conn.label}` : ""}`}</div>
          <div>{conn.data_as_of ? `${t("数据截至")} ${fmt(conn.data_as_of)}` : (conn.last_sync?.kind === "stopped" ? t("同步已暂停") : t("首次同步进行中"))}</div>
          {conn.status === "error" && <div style={{ color: "var(--qs-warn, #b45309)" }}>{t("授权已失效，请断开后重新连接")}</div>}
          {conn.api_notice && <div style={{ color: "var(--qs-warn, #b45309)" }}>{t("对方接口有变化")}{colon()}{td(String(conn.api_notice.detail || ""))}</div>}
        </div>
        <div style={{ display: "flex", gap: 8, flexWrap: "wrap", margin: "12px 0" }}>
          <QsBtn sm icon="refresh" disabled={busy} onClick={() => run(() => crmApi.sync(p.key), () => t("已开始重新同步，几分钟后刷新看结果"))}>{t("重新同步")}</QsBtn>
          <QsBtn sm disabled={busy} onClick={() => run(() => crmApi.stop(p.key), () => t("已暂停：这一页处理完就停，下次点「重新同步」从这里接着来"))}>{t("暂停同步")}</QsBtn>
          <QsBtn sm disabled={busy} onClick={() => run(() => crmApi.selftest(p.key), (r) => r?.ok ? t("连接正常") : `${t("连接有问题")}${colon()}${td(String(r?.kind_cn || ""))}`)}>{t("检查连接")}</QsBtn>
          <QsBtn sm disabled={busy} onClick={disconnect}>{t("断开")}</QsBtn>
        </div>
        <div style={{ fontSize: 13, fontWeight: 600, margin: "6px 0 4px" }}>{t("同步记录")}</div>
        {logErr ? <LoadFail msg={logErr} onRetry={() => void loadLogs()} color="var(--qs-warn)" />
          : logs === null ? <QsSkelRow i={0} />
          : !logs.length ? <div className="qs-note">{t("还没有同步记录")}</div>
          : <div style={{ maxHeight: 220, overflowY: "auto", fontSize: 12.5, lineHeight: 1.7 }}>
            {logs.map((l) => <div key={l.id} style={{ display: "flex", gap: 8, justifyContent: "space-between", borderBottom: "1px solid var(--qs-line, #eee)" }}>
              <span>{fmt(l.started_at)} · {l.run_by === "manual" ? t("手动") : t("自动")}</span>
              <span>{l.ok === null ? t("进行中") : l.ok ? `${Object.entries(l.got || {}).reduce((a: number, [, v]: any) => a + Number(v || 0), 0)} ${t("条")}${l.pending ? ` · ${t("还有没翻完的")}` : ""}` : `${t("没成")}${colon()}${td(String(l.kind_cn || l.kind || ""))}`}</span>
            </div>)}
          </div>}
      </>}
      {msg && <div role="status" style={{ marginTop: 12, fontSize: 13, color: "var(--qs-ink2, #4a4757)" }}>{msg}</div>}
    </QsModal>
  );
}
