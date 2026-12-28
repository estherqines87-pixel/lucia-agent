// 「渠道与数据」页的「数据导入」页签（只 2.0 外壳·老板 + 经理）：进销存 / 财务软件对接·永远只读。
// ① 导出文件：上传 → 认出哪家哪种表 → 列对应（可手动改）→ 样本预览（受管制品金额后端已隐藏）→ 确认导入进业务全景（参考层）。
// ② 导入记录：进度 / 结果 / 一键续跑或重跑 / 撤销（作废标记·不删）。③ 官方接口：即将开放 / 连接 / 立即同步 / 数据截至 / 断开。
// ④ 本地软件怎么导出。读接口失败分三态（404 = 需要升级服务端 / 其它 = LoadFail / 读到才显示）；不用原生 prompt / confirm / alert。
import { type CSSProperties, useCallback, useEffect, useRef, useState } from "react";
import { erpApi } from "./api";
import { uiConfirm } from "./confirm";
import { getLang, t, td, useLang } from "./i18n";
import { LoadFail, loadErrMsg } from "./panelState";
import { QsBtn, QsCard, QsPill, QsRow, QsSkelRow } from "./SysUI";

const input: CSSProperties = { width: "100%", boxSizing: "border-box", height: 34, borderRadius: 10, border: "1px solid #ebe9f1",
  padding: "0 10px", fontSize: 13.5, fontFamily: "inherit", color: "#18171d", background: "#faf9fc" };
const small: CSSProperties = { fontSize: 12.5, color: "#8d8a99" };
const STATUS: Record<string, string> = { running: "导入中", done: "已完成", partial: "部分没记进去", failed: "没有成功",
  revoked: "已撤销", interrupted: "中断了" };
const TONE: Record<string, "ok" | "bad" | "off" | "acc"> = { running: "acc", done: "ok", partial: "bad", failed: "bad", revoked: "off", interrupted: "bad" };
const API_STATE: Record<string, string> = { coming_soon: "即将开放", not_connected: "未连接", connected: "已连接",
  needs_reauth: "授权失效", error: "最近同步有异常" };
const API_TONE: Record<string, "ok" | "bad" | "off" | "acc"> = { coming_soon: "off", not_connected: "off", connected: "ok", needs_reauth: "bad", error: "bad" };
const BASIS: Record<string, string> = { official: "有官方依据", unverified: "按经验对上，请核对", generic: "按通用列名对上，请核对", manual: "手动指定" };

function when(ts?: number | null): string {
  if (!ts) return "";
  try { return new Date(ts * 1000).toLocaleString(getLang() === "zh" ? "zh-CN" : getLang() === "ms" ? "ms-MY" : "en-GB"); } catch { return ""; }
}

function openExternal(url: string): void {
  const d: any = (window as any).qkDesktop;
  if (d?.openExternal) { d.openExternal(url); return; }
  window.open(url, "_blank", "noopener,noreferrer");
}

function Fail({ err, title, retry }: { err: any; title: string; retry: () => void }) {
  return <QsCard title={t(title)}>{err?.status === 404
    ? <div style={{ color: "#c2410c", fontSize: 13.5 }}>{t("需要先升级服务端，才能在这里使用数据导入")}</div>
    : <LoadFail msg={loadErrMsg(err)} onRetry={retry} />}</QsCard>;
}

export default function ErpImport({ demo, isBoss, notify }: { demo?: boolean; isBoss?: boolean; notify: (m: string) => void }) {
  useLang();
  const [meta, setMeta] = useState<any>(null);
  const [metaErr, setMetaErr] = useState<any>(null);
  const [pv, setPv] = useState<any>(null);
  const [mapping, setMapping] = useState<Record<string, number | null>>({});
  const [edition, setEdition] = useState("");
  const [entity, setEntity] = useState("");
  const [dateFmt, setDateFmt] = useState("auto");   // D2-4：日期格式（自动 / 日月年 / 月日年）
  const [busy, setBusy] = useState(false);
  const [batches, setBatches] = useState<any[] | null>(demo ? [] : null);
  const [bErr, setBErr] = useState<any>(null);
  const [apis, setApis] = useState<any[] | null>(demo ? [] : null);
  const [aErr, setAErr] = useState<any>(null);
  const [form, setForm] = useState<{ key: string; values: Record<string, string> } | null>(null);
  const [acct, setAcct] = useState("");
  const fileRef = useRef<HTMLInputElement>(null);
  const poll = useRef<number | null>(null);

  const loadMeta = useCallback(() => {
    if (demo) return;
    setMetaErr(null);
    erpApi.vendors().then(setMeta).catch((e: any) => setMetaErr(e || {}));
  }, [demo]);
  const loadBatches = useCallback(() => {
    if (demo) return;
    setBErr(null);
    erpApi.batches().then((r: any) => setBatches(Array.isArray(r?.items) ? r.items : [])).catch((e: any) => setBErr(e || {}));
  }, [demo]);
  const loadApis = useCallback(() => {
    if (demo) return;
    setAErr(null);
    erpApi.apiStatus().then((r: any) => setApis(Array.isArray(r?.items) ? r.items : [])).catch((e: any) => setAErr(e || {}));
  }, [demo]);
  useEffect(() => { loadMeta(); loadBatches(); loadApis(); }, [loadMeta, loadBatches, loadApis]);
  // 有正在导入的批次：每 5 秒刷新一次进度
  useEffect(() => {
    const running = (batches || []).some((b) => b.status === "running");
    if (!running) return;
    const id = window.setTimeout(loadBatches, 5000);
    return () => window.clearTimeout(id);
  }, [batches, loadBatches]);
  useEffect(() => () => { if (poll.current) window.clearTimeout(poll.current); }, []);

  const fail = (e: any) => notify(loadErrMsg(e) ? td(loadErrMsg(e)) : t("没有成功，请稍后再试"));
  const absorb = (r: any) => { setPv(r); setMapping({ ...(r?.mapped || {}) }); };

  const upload = async (f: File | undefined) => {
    if (!f) return;
    if (demo) { notify(t("演示模式不会真的导入")); return; }
    setBusy(true);
    try { setDateFmt("auto"); absorb(await erpApi.preview(f)); setEdition(""); }
    catch (e: any) { fail(e); }
    finally { setBusy(false); if (fileRef.current) fileRef.current.value = ""; }
  };
  const remap = async (patch: { kind?: string; vendor?: string; mapping?: Record<string, number | null>; date_format?: string }) => {
    if (!pv?.token) return;
    setBusy(true);
    try {
      absorb(await erpApi.remap({ token: pv.token, kind: patch.kind ?? pv.kind ?? "", vendor: patch.vendor ?? pv.vendor_key ?? "",
        mapping: patch.mapping ?? mapping, date_format: patch.date_format ?? dateFmt }));
    } catch (e: any) { fail(e); }
    finally { setBusy(false); }
  };
  const commit = async () => {
    if (!pv?.token) return;
    if (!(await uiConfirm(t("确认导入？数据会记进业务全景作参考，不会改动系统里现有的产品、客户和订单，也不会往对方软件里写任何东西；之后可以整批撤销。")))) return;
    setBusy(true);
    try {
      await erpApi.commit({ token: pv.token, kind: pv.kind, vendor: pv.vendor_key || "", edition, legal_entity: entity.trim(), mapping,
        date_format: dateFmt });
      notify(t("已开始导入，进度见下面的导入记录"));
      setPv(null);
      loadBatches();
    } catch (e: any) { fail(e); }
    finally { setBusy(false); }
  };
  const act = async (b: any, kind: "revoke" | "resume") => {
    if (kind === "revoke" && !(await uiConfirm(t("撤销这一批？业务全景里这一批的记录会标记作废（不删除），之后不再作为参考。")))) return;
    setBusy(true);
    try {
      const r = kind === "revoke" ? await erpApi.revoke(b.id) : await erpApi.resume(b.id);
      notify(kind === "revoke" ? (r?.batch?.void_state === "pending" ? t("已撤销；业务全景的作废标记稍后自动补上") : t("已撤销"))
        : (r?.mode === "rerun_failed" ? t("已开始重跑没记进去的那几条") : t("已从中断的地方接着导入")));
      loadBatches();
    } catch (e: any) { fail(e); }
    finally { setBusy(false); }
  };

  const connect = async (a: any) => {
    if (demo) { notify(t("演示模式不会真的连接")); return; }
    if (a.mode === "direct") { setForm({ key: a.key, values: {} }); return; }
    if (a.key === "netsuite" && !acct.trim()) { notify(t("请先填 NetSuite 账户号")); return; }
    setBusy(true);
    try {
      const r = await erpApi.apiStart(a.key, getLang(), a.key === "netsuite" ? acct.trim() : "");
      openExternal(r.launch_url);
      const sid = r.session;
      const started = Date.now();
      const tick = async () => {
        try {
          const p = await erpApi.apiProgress(a.key, sid);
          if (p?.status === "done") { notify(t("已连接")); loadApis(); return; }
          if (p?.status === "failed") { notify(t("授权没有完成，请重新连接")); return; }
        } catch { /* 网络抖动：继续等 */ }
        if (Date.now() - started < 15 * 60 * 1000) poll.current = window.setTimeout(tick, 2500);
      };
      poll.current = window.setTimeout(tick, 2500);
    } catch (e: any) { fail(e); }
    finally { setBusy(false); }
  };
  const saveDirect = async () => {
    if (!form) return;
    setBusy(true);
    try { await erpApi.apiDirect(form.key, form.values); notify(t("已连接")); setForm(null); loadApis(); }
    catch (e: any) { fail(e); }
    finally { setBusy(false); }
  };
  const syncNow = async (a: any) => {
    setBusy(true);
    try { await erpApi.apiSync(a.key); notify(t("已开始同步，结果见下面的导入记录")); window.setTimeout(loadBatches, 3000); }
    catch (e: any) { fail(e); }
    finally { setBusy(false); }
  };
  const disconnect = async (a: any) => {
    if (!(await uiConfirm(t("断开这个官方接口？已经记进业务全景的数据不会删除（要撤就撤对应的批次）。")))) return;
    setBusy(true);
    try { await erpApi.apiDisconnect(a.key); notify(t("已断开")); loadApis(); }
    catch (e: any) { fail(e); }
    finally { setBusy(false); }
  };

  const kinds: any[] = meta?.kinds || [];
  const fields: any[] = pv?.fields || [];
  const header: string[] = pv?.header || [];
  return (<>
    {metaErr ? <Fail err={metaErr} title="导入导出文件" retry={loadMeta} /> : (
      <QsCard title={t("导入导出文件")} sub={t("只读你导出的文件，不往对方软件里写任何东西")}>
        <div style={{ ...small, marginBottom: 10 }}>
          {t("支持国内外常用的进销存 / 财务软件导出的 Excel 或 CSV（存货、客户、销售单、库存、应收、记账流水）。单个文件最大 95MB；导出时请保留软件自带的列名。")}
        </div>
        <input ref={fileRef} type="file" accept=".csv,.xlsx,.xlsm,.txt,.tsv" style={{ display: "none" }} onChange={(e) => void upload(e.target.files?.[0])} />
        {meta && meta.can_import === false && <div style={{ ...small, color: "#c2410c", marginBottom: 10 }}>
          {td(meta.no_key_note || "") || t("这台服务器还没有配置加密钥匙，暂时不能导入导出文件。")}</div>}
        <QsBtn kind="pri" disabled={busy || (meta && meta.can_import === false)} onClick={() => fileRef.current?.click()}>{busy && !pv ? t("正在读取…") : t("选择导出文件")}</QsBtn>
        {pv && (
          <div style={{ marginTop: 14, display: "flex", flexDirection: "column", gap: 12 }}>
            <div style={{ fontSize: 13.5 }}>
              {t("认出")}: <b>{td(pv.vendor || "")}</b>{pv.kind_cn ? <> · <b>{td(pv.kind_cn)}</b></> : null} · {pv.rows} {t("行")}
              {(pv.vendor_candidates || []).length > 0 && <span style={small}> · {t("也可能是")} {(pv.vendor_candidates || []).map((c: any) => td(c.name)).join(" / ")}</span>}
            </div>
            {pv.note && <div style={small}>{td(pv.note)}</div>}
            <div style={{ display: "flex", gap: 10, flexWrap: "wrap" }}>
              <label style={{ flex: "1 1 200px" }}><div style={small}>{t("是哪家软件")}</div>
                <select style={input} value={pv.vendor_key || ""} disabled={busy} onChange={(e) => void remap({ vendor: e.target.value })}>
                  <option value="">{t("没认出是哪家")}</option>
                  {(meta?.vendors || []).map((v: any) => <option key={v.key} value={v.key}>{td(v.name)}</option>)}
                </select></label>
              <label style={{ flex: "1 1 160px" }}><div style={small}>{t("表的种类")}</div>
                <select style={input} value={pv.kind || ""} disabled={busy} onChange={(e) => void remap({ kind: e.target.value, mapping: {} })}>
                  <option value="">{t("请选择")}</option>
                  {kinds.map((k: any) => <option key={k.key} value={k.key}>{td(k.name)}</option>)}
                </select></label>
              {(pv.editions || []).length > 0 && <label style={{ flex: "1 1 160px" }}><div style={small}>{t("版本")}</div>
                <select style={input} value={edition} onChange={(e) => setEdition(e.target.value)}>
                  <option value="">{t("不确定")}</option>
                  {(pv.editions || []).map((x: any) => <option key={x.key} value={x.key}>{td(x.name)}</option>)}
                </select></label>}
              <label style={{ flex: "1 1 180px" }}><div style={small}>{t("所属主体（集团有多个公司时填，可不填）")}</div>
                <input style={input} maxLength={80} value={entity} onChange={(e) => setEntity(e.target.value)} /></label>
              {pv.date_format?.needed && <label style={{ flex: "1 1 160px" }}><div style={small}>{t("日期格式")}</div>
                <select style={input} value={dateFmt} disabled={busy} onChange={(e) => { setDateFmt(e.target.value); void remap({ date_format: e.target.value }); }}>
                  <option value="auto">{t("自动")}</option>
                  <option value="dmy">{t("日/月/年")}</option>
                  <option value="mdy">{t("月/日/年")}</option>
                </select></label>}
            </div>
            {pv.date_format?.needed && pv.date_format?.note && <div style={{ ...small, color: pv.date_format.need_choice ? "#c2410c" : "#8d8a99" }}>
              {td(pv.date_format.note)}</div>}
            {fields.length > 0 && <div>
              <div style={{ ...small, marginBottom: 6 }}>{t("列对应（可以手动改）")}</div>
              {fields.map((f: any, i: number) => (
                <QsRow key={f.key} i={i} first={i === 0} title={<>{td(f.name)}{f.money && <span style={{ marginLeft: 6 }}><QsPill tone="acc">{t("金额")}</QsPill></span>}
                  {f.pii && <span style={{ marginLeft: 6 }}><QsPill tone="off">{t("只记指纹")}</QsPill></span>}</>}
                  desc={pv.basis?.[f.key] ? t(BASIS[pv.basis[f.key]] || "") : t("没对上")}
                  right={<select style={{ ...input, width: 200 }} disabled={busy} value={mapping[f.key] ?? ""}
                    onChange={(e) => { const v = e.target.value === "" ? null : Number(e.target.value); const m = { ...mapping, [f.key]: v };
                      setMapping(m); void remap({ mapping: m }); }}>
                    <option value="">{t("（不对应）")}</option>
                    {header.map((h: string, j: number) => <option key={j} value={j}>{h}</option>)}
                  </select>} />
              ))}
            </div>}
            {(pv.sample || []).length > 0 && <div style={{ overflowX: "auto" }}>
              <div style={{ ...small, marginBottom: 6 }}>{t("样本（前几行）")}</div>
              <table style={{ borderCollapse: "collapse", fontSize: 12.5, minWidth: "100%" }}><thead><tr>
                {Object.keys(pv.mapped || {}).map((k) => <th key={k} style={{ textAlign: "left", padding: "4px 8px", color: "#8d8a99", fontWeight: 500 }}>
                  {td(fields.find((f: any) => f.key === k)?.name || k)}</th>)}
              </tr></thead><tbody>
                {(pv.sample || []).map((r: any, i: number) => <tr key={i}>{Object.keys(pv.mapped || {}).map((k) =>
                  <td key={k} style={{ padding: "4px 8px", borderTop: "1px solid #f0eef5" }}>{td(String(r[k] ?? ""))}</td>)}</tr>)}
              </tbody></table>
            </div>}
            {pv.hidden_cells > 0 && <div style={small}>{t("受管制品那几行的单价 / 金额已隐藏，导入时也不会记进去。")}</div>}
            {pv.names_unavailable && <div style={{ ...small, color: "#c2410c" }}>{t("现在读不到受管制品名单：金额全部隐藏，暂时不能导入。")}</div>}
            {pv.kept_as_custom > 0 && <div style={small}>{t("对不上统一字段的列会原样保留下来（像个人信息的只记指纹）。")} ({pv.kept_as_custom})</div>}
            {pv.too_many_rows && <div style={{ ...small, color: "#c2410c" }}>{t("超过单次导入的行数上限，请在软件里分批导出。")}</div>}
            {!pv.token && !pv.too_many_rows && <div style={{ ...small, color: "#c2410c" }}>{t("这份预览暂时不能导入（服务器暂存没成功），请稍后重新上传。")}</div>}
            <div style={{ display: "flex", gap: 8 }}>
              <QsBtn kind="pri" disabled={busy || !pv.ok || !pv.token || pv.names_unavailable || !!pv.date_format?.need_choice} onClick={() => void commit()}>{t("确认导入")}</QsBtn>
              <QsBtn disabled={busy} onClick={() => setPv(null)}>{t("取消")}</QsBtn>
            </div>
          </div>
        )}
      </QsCard>
    )}
    {bErr ? <Fail err={bErr} title="导入记录" retry={loadBatches} /> : (
      <QsCard title={t("导入记录")} sub={t("文件导入与官方接口同步都在这里；撤销 = 业务全景里这一批标记作废，不删除")}>
        {batches === null ? <QsSkelRow i={0} />
          : batches.length === 0 ? <div style={{ fontSize: 13.5, color: "#8d8a99" }}>{t("还没有导入过")}</div>
            : batches.map((b: any, i: number) => (
              <QsRow key={b.id} i={i} first={i === 0}
                title={<>{b.name || td(b.vendor_name)} · {td(b.kind_cn)}<span style={{ marginLeft: 8 }}><QsPill tone={TONE[b.status] || "off"}>{t(STATUS[b.status] || b.status)}</QsPill></span></>}
                desc={`${td(b.vendor_name)} · ${b.via === "api" ? t("官方接口") : t("导出文件")} · ${t("数据截至")} ${when(b.created_at)} · ${b.rows_done}/${b.rows_total || b.rows_done} ${t("行")} · ${t("记进")} ${b.assertions}${b.masked ? ` · ${t("依规隐藏")} ${b.masked}` : ""}${b.failed ? ` · ${t("没记进去")} ${b.failed}` : ""}${b.void_state === "pending" ? ` · ${t("作废标记待补")}` : ""}`}
                right={<div style={{ display: "flex", gap: 6, flexWrap: "wrap", justifyContent: "flex-end" }}>
                  {b.via === "file" && ["interrupted", "failed", "partial"].includes(b.status) && <QsBtn sm disabled={busy} onClick={() => void act(b, "resume")}>{t("一键重跑")}</QsBtn>}
                  {b.status !== "revoked" && b.status !== "running" && <QsBtn sm kind="danger" disabled={busy} onClick={() => void act(b, "revoke")}>{t("撤销")}</QsBtn>}
                </div>} />
            ))}
      </QsCard>
    )}
    {aErr ? <Fail err={aErr} title="官方接口（只读）" retry={loadApis} /> : (
      <QsCard title={t("官方接口（只读）")} sub={t("连上后每小时自动增量同步；只查数据，不往对方软件里写任何东西")}>
        {apis === null ? <QsSkelRow i={0} /> : apis.map((a: any, i: number) => (
          <QsRow key={a.key} i={i} first={i === 0}
            title={<>{td(a.name)}{a.label ? <span style={small}> · {a.label}</span> : null}<span style={{ marginLeft: 8 }}><QsPill tone={API_TONE[a.state] || "off"}>{t(API_STATE[a.state] || a.state)}</QsPill></span></>}
            desc={[a.state === "coming_soon" ? td(a.reason || a.note) : td(a.note),
              ...(a.kinds || []).filter((k: any) => k.as_of || k.error).map((k: any) => `${td(kinds.find((x: any) => x.key === k.kind)?.name || k.kind)}: ${k.as_of ? `${t("数据截至")} ${when(k.as_of)}` : ""}${k.error ? ` · ${t("上次没成功")}` : ""}${k.resumable ? ` · ${t("下次从断点接着拉")}` : ""}`),
              a.health ? td(a.health) : ""].filter(Boolean).join(" · ")}
            right={a.state === "coming_soon" ? null : <div style={{ display: "flex", gap: 6, flexWrap: "wrap", justifyContent: "flex-end", alignItems: "center" }}>
              {a.key === "netsuite" && a.state === "not_connected" && isBoss && <input style={{ ...input, width: 150 }} placeholder={t("NetSuite 账户号")} value={acct} onChange={(e) => setAcct(e.target.value)} />}
              {(a.state === "not_connected" || a.state === "needs_reauth") && isBoss && <QsBtn sm kind="pri" disabled={busy} onClick={() => void connect(a)}>{a.mode === "direct" ? t("填写接口凭证") : t("连接")}</QsBtn>}
              {(a.state === "connected" || a.state === "error") && <QsBtn sm disabled={busy} onClick={() => void syncNow(a)}>{t("立即同步")}</QsBtn>}
              {a.state !== "not_connected" && isBoss && <QsBtn sm kind="danger" disabled={busy} onClick={() => void disconnect(a)}>{t("断开")}</QsBtn>}
            </div>} />
        ))}
        {form && <div style={{ marginTop: 12, display: "flex", flexDirection: "column", gap: 8 }}>
          {((apis || []).find((a: any) => a.key === form.key)?.fields || []).map((f: any) => (
            <label key={f.key}><div style={small}>{td(f.name)}</div>
              <input style={input} type={f.secret ? "password" : "text"} autoComplete="off" spellCheck={false} value={form.values[f.key] || ""}
                onChange={(e) => setForm({ ...form, values: { ...form.values, [f.key]: e.target.value } })} /></label>
          ))}
          <div style={small}>{t("凭证只存在本机（加密），保存前会先试登录一次。")}</div>
          <div style={{ display: "flex", gap: 8 }}>
            <QsBtn kind="pri" disabled={busy} onClick={() => void saveDirect()}>{t("保存并连接")}</QsBtn>
            <QsBtn disabled={busy} onClick={() => setForm(null)}>{t("取消")}</QsBtn>
          </div>
        </div>}
      </QsCard>
    )}
    {meta && (meta.guides || []).length > 0 && (
      <QsCard title={t("本地软件怎么导出")} sub={t("装在公司电脑上的软件：在软件里导出成 Excel / CSV 再上传")}>
        {(meta.guides || []).map((g: any, i: number) => (
          <QsRow key={g.key} i={i} first={i === 0} title={td(g.name)} desc={td(g.steps)} />
        ))}
      </QsCard>
    )}
  </>);
}
