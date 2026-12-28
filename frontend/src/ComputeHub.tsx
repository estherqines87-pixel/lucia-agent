// 2.0「分析工具」页——计算沙箱的复用与可信：预置模板（所有人能看·毛利模板只给老板和经理）/ 公司口径（老板和经理定、员工
//   看不敏感的）后续各项在这里加：算法库（18）/ 我的计算记录（25）/ 定时重算（19）/ 数据快照（67）。只被 2.0 外壳
//   LiquidApp 引用；老版两壳不碰。读接口失败分三态：404＝需要升级服务端 / 其它＝LoadFail（后端说明 + 重试）/ 读到才显示
//   ——读不到绝不显示成「没有口径」。确认一律 uiConfirm，不用原生弹窗。口径文字是资料：原样显示（不送 AI 翻译）。
import { useCallback, useEffect, useState } from "react";
import { api } from "./api";
import ComputeRuns from "./ComputeRuns";
import { uiConfirm } from "./confirm";
import { getLang, t, td, tf, useLang, tn } from "./i18n";
import { RefAtt } from "./OutputFile";
import { LoadFail, loadErrMsg } from "./panelState";
import SegSlide from "./SegSlide";
import { QsBtn, QsCard, QsPill, QsRow, QsSkelRow, QsSwitch } from "./SysUI";

type Tab = "tpl" | "metric" | "algo" | "sched" | "snap" | "mine";
type Load = "loading" | "ok" | "old" | "err" | "deny";
type Metric = { key: string; name: string; definition: string; formula: string; aliases: string[]; sensitive: boolean;
  version: number; updated_at: number | null };

const DEMO_TPL = [
  { id: "rfm", version: "1.0", title: "客户分层（RFM）", summary: "按最近一次购买、购买次数、金额把客户分成 8 层", params: { customer: "客户列" }, sensitive: false, allowed: true },
  { id: "abc", version: "1.0", title: "库存 ABC 分类", summary: "按金额从大到小累计：前 80% 为 A、到 95% 为 B、其余为 C（界线可改）", params: { item: "项目列" }, sensitive: false, allowed: true },
  { id: "margin", version: "1.0", title: "毛利分析", summary: "按分组算销售额、成本、毛利与毛利率（只有老板 / 经理能用）", params: { group: "分组列" }, sensitive: true, allowed: true },
];
const DEMO_METRICS: Metric[] = [
  { key: "sales_amount", name: "销售额", definition: "已完成（已发货 / 已签收）订单的成交金额合计；不含已取消、已退货的订单；按下单日期归月份。",
    formula: "sum(订单金额) where 状态 in (已完成)", aliases: ["营收"], sensitive: false, version: 2, updated_at: Math.floor(Date.now() / 1000) - 86400 },
];

function useLoad<T>(fn: () => Promise<T>, demoVal: T, demo?: boolean) {
  const [data, setData] = useState<T | null>(demo ? demoVal : null);
  const [st, setSt] = useState<Load>(demo ? "ok" : "loading");
  const [err, setErr] = useState("");
  const load = useCallback(async () => {
    if (demo) { setData(demoVal); setSt("ok"); return; }
    try { setData(await fn()); setSt("ok"); }
    catch (e: any) { setData(null); setSt(e?.status === 404 ? "old" : e?.status === 403 ? "deny" : "err"); setErr(loadErrMsg(e)); }
  }, [demo]);   // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { void load(); }, [load]);
  return { data, st, err, load, setSt };
}

function Status({ st, err, retry, old }: { st: Load; err: string; retry: () => void; old: string }) {
  if (st === "loading") return <>{[0, 1].map((i) => <QsSkelRow key={i} i={i} />)}</>;
  if (st === "old") return <div className="qs-note">{t(old)}</div>;
  if (st === "deny") return <div className="qs-note">{t("这一页是经营数据，只有老板和经理能看。")}</div>;
  if (st === "err") return <LoadFail msg={err} onRetry={retry} color="var(--qs-warn)" />;
  return null;
}

// ── 预置模板──────────────────────────────────────────────────────
function Templates({ demo }: { demo?: boolean }) {
  const lang = getLang();
  const { data, st, err, load, setSt } = useLoad<any>(() => api.computeTemplates(lang), { items: DEMO_TPL }, demo);
  const items: any[] = data?.items || [];
  return (
    <QsCard title={t("预置分析模板")} sub={t("在对话里对 Atlas 说「用客户分层模板分析我上传的表」就会照固定程序算；列名对不上它会问你")}>
      {st !== "ok" ? <Status st={st} err={err} retry={() => { setSt("loading"); void load(); }} old="需要升级服务端后才能使用分析工具" />
        : items.map((it, i) => (
          <QsRow key={it.id} i={i} first={i === 0} title={td(String(it.title || ""))}
            desc={`${td(String(it.summary || ""))} · ${t("版本")} ${it.version}`}
            why={`${t("要的列")}：${Object.values(it.params || {}).map((x) => td(String(x))).join("、")}`}
            right={it.allowed ? (it.sensitive ? <QsPill tone="acc">{t("只给老板和经理")}</QsPill> : <QsPill tone="ok">{t("可用")}</QsPill>)
              : <QsPill tone="off">{t("只有老板和经理能用")}</QsPill>} />
        ))}
      <div className="qs-note">{t("模板程序是出厂固定的，和 AI 写的程序一样在隔离环境里跑；受管制品类的价格与金额照样自动隐藏。")}</div>
    </QsCard>
  );
}

// ── 公司口径──────────────────────────────────────────────────────
const EMPTY = { key: "", name: "", definition: "", formula: "", aliases: "" };

function Metrics({ demo, notify }: { demo?: boolean; notify: (m: string) => void }) {
  const { data, st, err, load, setSt } = useLoad<any>(() => api.computeMetrics(),
    { items: DEMO_METRICS, can_edit: true, suggested: [], max: 40 }, demo);
  const [form, setForm] = useState<typeof EMPTY | null>(null);
  const [busy, setBusy] = useState(false);
  const items: Metric[] = data?.items || [];
  const can = !!data?.can_edit;
  const edit = (m?: Metric | { key: string; name: string; definition: string; formula: string }) =>
    setForm(m ? { key: m.key, name: m.name, definition: m.definition, formula: m.formula || "",
      aliases: ("aliases" in m ? (m as Metric).aliases : []).join("、") } : { ...EMPTY });
  const save = async () => {
    if (!form || busy) return;
    if (demo) { notify(t("演示模式下不会真的执行")); return; }
    if (!form.name.trim() || !form.definition.trim()) { notify(t("指标名字和口径说明都要填。")); return; }
    setBusy(true);
    try {
      const r: any = await api.computeMetricSet({ key: form.key, name: form.name, definition: form.definition, formula: form.formula,
        aliases: form.aliases.split(/[、,，\s]+/).map((x) => x.trim()).filter(Boolean) });
      notify(r?.item?.neutralized ? t("已保存；口径里有像指令的话，已按资料处理") : t("已保存"));
      setForm(null); await load();
    } catch (e: any) { if (!e?.cancelled) notify(td(String(e?.detail || "")) || t("操作没成功，请稍后再试")); }
    finally { setBusy(false); }
  };
  const archive = async (m: Metric) => {
    if (demo) { notify(t("演示模式下不会真的执行")); return; }
    if (!(await uiConfirm(t("停用这个口径？停用后 AI 同事算数时不再带上它（记录会保留）。")))) return;
    try { await api.computeMetricArchive(m.key); notify(t("已停用")); await load(); }
    catch (e: any) { notify(td(String(e?.detail || "")) || t("操作没成功，请稍后再试")); }
  };
  const field = (k: keyof typeof EMPTY, ph: string, area?: boolean, max = 600) => {
    const v = form ? form[k] : "";
    const on = (x: string) => setForm((f) => (f ? { ...f, [k]: x } : f));
    return area
      ? <textarea className="qs-input" style={{ width: "100%", height: 72, padding: "8px 12px", boxSizing: "border-box" }} value={v}
          maxLength={max} placeholder={t(ph)} aria-label={t(ph)} onChange={(e) => on(e.target.value)} />
      : <input className="qs-input" style={{ width: "100%", boxSizing: "border-box" }} value={v} maxLength={max}
          placeholder={t(ph)} aria-label={t(ph)} onChange={(e) => on(e.target.value)} />;
  };
  return (
    <QsCard title={t("公司指标口径")} sub={t("毛利、销售额、回款这些怎么算定一次，全公司一致；AI 同事写程序算数时自动带上")}
      action={can && st === "ok" && !form ? <QsBtn sm kind="pri" onClick={() => edit()}>{t("新增口径")}</QsBtn> : undefined}>
      {st !== "ok" ? <Status st={st} err={err} retry={() => { setSt("loading"); void load(); }} old="需要升级服务端后才能使用分析工具" /> : (
        <>
          {form && (
            <div className="qs-in" style={{ display: "grid", gap: 8, padding: "10px 0 12px" }}>
              {field("name", "指标名字，例如：销售额", false, 40)}
              {field("definition", "大白话写清口径：算哪些、不算哪些、按什么日期归月份", true, 600)}
              {field("formula", "算法（可不填），例如：sum(订单金额) where 状态 = 已完成", false, 300)}
              {field("aliases", "别名（可不填，用顿号隔开），例如：营收、成交额", false, 200)}
              <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
                <QsBtn sm kind="pri" disabled={busy} onClick={save}>{t("保存")}</QsBtn>
                <QsBtn sm disabled={busy} onClick={() => setForm(null)}>{t("取消")}</QsBtn>
              </div>
              <div className="qs-note">{t("涉及毛利、成本、出厂价的口径会自动标为敏感，只有老板和经理看得到、用得上。")}</div>
            </div>
          )}
          {!items.length ? <div className="qs-note">{can ? t("还没定过口径。可以从下面的示例改起。") : t("老板和经理还没定过口径。")}</div>
            : items.map((m, i) => (
              <QsRow key={m.key} i={i} first={i === 0} title={m.name}
                tag={m.sensitive ? <QsPill tone="acc">{t("敏感·只给老板和经理")}</QsPill> : undefined}
                desc={m.definition}
                why={[m.formula ? `${t("算法")}：${m.formula}` : "", m.aliases.length ? `${t("别名")}：${m.aliases.join("、")}` : "",
                  `${t("版本")} ${m.version}`].filter(Boolean).join(" · ")}
                right={can ? <span style={{ display: "flex", gap: 6 }}>
                  <QsBtn sm onClick={() => edit(m)}>{t("修改")}</QsBtn>
                  <QsBtn sm kind="danger" onClick={() => archive(m)}>{t("停用")}</QsBtn>
                </span> : undefined} />
            ))}
          {can && !form && (data?.suggested || []).filter((s: any) => !items.some((m) => m.key === s.key)).map((s: any, i: number) => (
            <QsRow key={`s-${s.key}`} i={i} title={`${t("示例")}：${td(String(s.name))}`} desc={td(String(s.definition))}
              right={<QsBtn sm onClick={() => edit({ key: s.key, name: td(String(s.name)), definition: td(String(s.definition)), formula: String(s.formula || "") })}>
                {t("用这个改")}</QsBtn>} />
          ))}
        </>
      )}
    </QsCard>
  );
}

// ── 算法库──────────────────────────────────────────────────────────
type Algo = { id: string; name: string; version: number; scope: string; sensitive: boolean; purpose: string; code_len: number;
  tool_versions: Record<string, string>; owner: string; mine?: boolean; can_manage?: boolean; at: number | null };
const DEMO_ALGOS: Algo[] = [{ id: "a_demo000000000000", name: "月度客户分层", version: 2, scope: "company", sensitive: false,
  purpose: "每月按 RFM 分层看重要客户", code_len: 2400, tool_versions: { pandas: "2.2.3" }, owner: "Olivia Hayes", mine: true, can_manage: true,
  at: Math.floor(Date.now() / 1000) - 3 * 86400 }];

function Algos({ demo, notify }: { demo?: boolean; notify: (m: string) => void }) {
  const { data, st, err, load, setSt } = useLoad<any>(() => api.computeAlgos(), { items: DEMO_ALGOS, can_share: true }, demo);
  const [open, setOpen] = useState("");
  const [code, setCode] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState("");
  const items: Algo[] = data?.items || [];
  const fail = (e: any) => { if (!e?.cancelled) notify(td(String(e?.detail || "")) || t("操作没成功，请稍后再试")); };
  const view = async (a: Algo) => {
    if (open === a.id) { setOpen(""); return; }
    if (demo) { notify(t("演示模式下不会真的执行")); return; }
    if (code[a.id]) { setOpen(a.id); return; }
    if (busy) return;
    setBusy(a.id);
    try { const g: any = await api.computeAlgoCode(a.id); setCode((c) => ({ ...c, [a.id]: String(g?.code || "") })); setOpen(a.id); }
    catch (e: any) { fail(e); } finally { setBusy(""); }
  };
  const share = async (a: Algo) => {
    if (demo) { notify(t("演示模式下不会真的执行")); return; }
    const on = a.scope !== "company";
    if (on && !(await uiConfirm(t("共享给全公司？有「写程序算数」能力的同事都能让 Atlas 直接用这个算法。")))) return;
    try { await api.computeAlgoShare(a.id, on); notify(on ? t("已共享给全公司") : t("已改为只自己用")); await load(); } catch (e: any) { fail(e); }
  };
  const archive = async (a: Algo) => {
    if (demo) { notify(t("演示模式下不会真的执行")); return; }
    if (!(await uiConfirm(t("停用这个算法？停用后 AI 同事不再用它，用它的定时重算也会停（记录会保留）。")))) return;
    try { await api.computeAlgoArchive(a.id); notify(t("已停用")); await load(); } catch (e: any) { fail(e); }
  };
  return (
    <QsCard title={t("算法库")} sub={t("算对了的程序起名存下来，下次让 Atlas 直接用；在对话里说「这个算对了，存下来叫……」就行")}>
      {st !== "ok" ? <Status st={st} err={err} retry={() => { setSt("loading"); void load(); }} old="需要升级服务端后才能使用分析工具" />
        : !items.length ? <div className="qs-note">{t("算法库还是空的。")}</div>
        : items.map((a, i) => (
          <QsRow key={a.id} i={i} first={i === 0} title={`${a.name} · v${a.version}`}
            tag={<>{a.scope === "company" ? <QsPill tone="ok">{t("全公司可用")}</QsPill> : <QsPill tone="off">{t("只自己用")}</QsPill>}
              {a.sensitive ? <QsPill tone="acc">{t("敏感·只给老板和经理")}</QsPill> : null}</>}
            desc={[a.purpose, a.owner ? `${t("存的人")}：${a.owner}` : "", `algo:${a.id}`].filter(Boolean).join(" · ")}
            why={Object.keys(a.tool_versions || {}).length ? `${t("存的时候的工具版本")}：${Object.entries(a.tool_versions).slice(0, 6).map(([k, v]) => `${k} ${v}`).join("、")}` : undefined}
            right={a.can_manage ? <span style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
              <QsBtn sm disabled={!!busy} onClick={() => view(a)}>{open === a.id ? t("收起") : t("查看程序")}</QsBtn>
              {data?.can_share && <QsBtn sm onClick={() => share(a)}>{a.scope === "company" ? t("改为只自己用") : t("共享给全公司")}</QsBtn>}
              <QsBtn sm kind="danger" onClick={() => archive(a)}>{t("停用")}</QsBtn>
            </span> : undefined}>
            {open === a.id && (
              <pre style={{ margin: "8px 0 2px", padding: "10px 12px", background: "#f7f6fa", borderRadius: 12, fontSize: 12, lineHeight: 1.55,
                maxHeight: 360, overflow: "auto", whiteSpace: "pre", fontFamily: "ui-monospace, Menlo, Consolas, monospace" }}>{code[a.id]}</pre>
            )}
          </QsRow>
        ))}
      <div className="qs-note">{t("程序原文加密保存；查看程序要再验一次身份，只有存的人和老板能看。涉及毛利、成本、出厂价的算法只给老板和经理。")}</div>
    </QsCard>
  );
}

// ── 定时重算──────────────────────────────────────────────────────
type Sched = { id: string; name: string; program: string; inputs: string[]; cadence: string; weekday: number | null;
  monthday: number | null; hour: number; status: string; paused_reason: string; next_run_at: number | null; last_run_at: number | null;
  last_status: string; last_summary: string; last_files: any[]; owner: string; fingerprint: string; mine?: boolean; can_manage?: boolean };
const WEEK = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"];
const DS_NAME: Record<string, string> = { inventory: "库存", customers: "客户", orders: "订单", prices: "价格" };
const LAST: Record<string, string> = { ok: "上次算好了", failed: "上次没算成", paused: "已暂停", skipped_disabled: "开关关着，上次跳过了" };
const DEMO_SCHED: Sched[] = [{ id: "s_demo000000000000", name: "每周销售二八", program: "tpl:pareto", inputs: ["live:orders"], cadence: "weekly",
  weekday: 0, monthday: null, hour: 7, status: "active", paused_reason: "", next_run_at: Math.floor(Date.now() / 1000) + 86400 * 2,
  last_run_at: Math.floor(Date.now() / 1000) - 86400 * 5, last_status: "ok", last_summary: "合计自检：结果表「二八分析」的「金额」合计和系统数据（live:orders）里「金额」合计对得上。",
  last_files: [], owner: "Olivia Hayes", fingerprint: "a080a35d1914", mine: true, can_manage: true }];
const when = (x: Sched) => {
  const hh = `${String(x.hour).padStart(2, "0")}:00`;
  if (x.cadence === "daily") return `${t("每天")} ${hh}`;
  if (x.cadence === "weekly") return `${t("每周")}${t(WEEK[Number(x.weekday || 0)] || "周一")} ${hh}`;
  return `${t("每月")} ${x.monthday || 1} ${t("号")} ${hh}`;
};
const dsLabel = (ref: string) => {
  const m = /^(live|snapshot):(?:(?:latest|[\d-]+):)?([a-z]+)$/.exec(ref);
  if (!m) return ref;
  return `${t(DS_NAME[m[2]] || m[2])}（${m[1] === "live" ? t("当时的数据") : t("最近一份快照")}）`;
};
const NEW_SCHED = { name: "", program: "", sets: ["orders"], src: "live", cadence: "weekly", hour: 7, weekday: 0, monthday: 1 };

function Schedules({ demo, notify }: { demo?: boolean; notify: (m: string) => void }) {
  const { data, st, err, load, setSt } = useLoad<any>(() => api.computeSchedules(),
    { items: DEMO_SCHED, can_create: true, enabled: true, is_boss: true, datasets: Object.keys(DS_NAME).map((k) => ({ key: k })) }, demo);
  const [form, setForm] = useState<typeof NEW_SCHED | null>(null);
  const [progs, setProgs] = useState<Array<[string, string]>>([]);
  const [busy, setBusy] = useState("");
  const items: Sched[] = data?.items || [];
  const fail = (e: any) => { if (!e?.cancelled) notify(td(String(e?.detail || "")) || t("操作没成功，请稍后再试")); };
  const openForm = async () => {
    setForm({ ...NEW_SCHED });
    if (demo) { setProgs([["tpl:pareto", t("二八分析")]]); return; }
    try {
      const [tp, al]: any[] = await Promise.all([api.computeTemplates(getLang()), api.computeAlgos()]);
      setProgs([...(al?.items || []).map((a: any) => [`algo:${a.id}`, `${t("算法库")}：${a.name} v${a.version}`] as [string, string]),
        ...(tp?.items || []).filter((x: any) => x.allowed).map((x: any) => [`tpl:${x.id}`, `${t("预置模板")}：${td(String(x.title))}`] as [string, string])]);
    } catch (e: any) { fail(e); }
  };
  const act = async (x: Sched, a: "pause" | "resume" | "delete" | "run-now") => {
    if (demo) { notify(t("演示模式下不会真的执行")); return; }
    if (a === "delete" && !(await uiConfirm(t("删除这个定时重算？以后不再自动跑（记录会保留）。")))) return;
    if (busy) return;
    setBusy(x.id);
    try {
      if (a === "resume") await api.computeScheduleResume(x.id);
      else await api.computeScheduleAction(x.id, a);
      notify(a === "run-now" ? t("已开始，算好了会在通知中心告诉你") : a === "pause" ? t("已暂停") : a === "resume" ? t("已恢复") : t("已删除"));
      await load();
    } catch (e: any) { fail(e); } finally { setBusy(""); }
  };
  const save = async () => {
    if (!form || busy) return;
    if (demo) { notify(t("演示模式下不会真的执行")); return; }
    if (!form.name.trim() || !form.program || !form.sets.length) { notify(t("名字、程序和数据都要选。")); return; }
    setBusy("new");
    try {
      const { sets, src, ...rest } = form;
      await api.computeScheduleCreate({ ...rest, inputs: sets.map((k) => `${src === "live" ? "live" : "snapshot:latest"}:${k}`), lang: getLang() });
      notify(t("已建好并锁定程序；以后程序变了会先停下来等你确认")); setForm(null); await load();
    } catch (e: any) { fail(e); } finally { setBusy(""); }
  };
  const toggleFlag = async () => {
    if (demo) { notify(t("演示模式下不会真的执行")); return; }
    try { await api.setFlag("FF_COMPUTE_SCHEDULE", !data?.enabled); await load(); } catch (e: any) { fail(e); }
  };
  const sel = { height: 34, borderRadius: 8 } as const;
  return (
    <QsCard title={t("定时重算")} sub={t("算法或模板确认后锁定，按时用系统数据自动算；每次都按设的人的身份判权限，算好了进通知中心")}
      action={data?.can_create && st === "ok" && !form ? <QsBtn sm kind="pri" onClick={() => void openForm()}>{t("新建定时重算")}</QsBtn> : undefined}>
      {st !== "ok" ? <Status st={st} err={err} retry={() => { setSt("loading"); void load(); }} old="需要升级服务端后才能使用分析工具" /> : (
        <>
          {!data?.can_create && <div className="qs-note">{t("定时重算要用系统里的经营数据，只有老板和经理能设。")}</div>}
          {data?.can_create && (
            <div className="qs-note" style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
              <span>{data?.enabled ? t("定时重算已打开") : t("定时重算关着：到点不跑（已设的不会被删掉）")}</span>
              {data?.is_boss && <QsBtn sm onClick={() => void toggleFlag()}>{data?.enabled ? t("关闭") : t("打开")}</QsBtn>}
            </div>
          )}
          {form && (
            <div className="qs-in" style={{ display: "grid", gap: 8, padding: "10px 0 12px" }}>
              <input className="qs-input" value={form.name} maxLength={40} placeholder={t("名字，例如：每周销售二八")} aria-label={t("名字")}
                onChange={(e) => setForm((f) => (f ? { ...f, name: e.target.value } : f))} />
              <select className="qs-input" style={sel} value={form.program} aria-label={t("程序")}
                onChange={(e) => setForm((f) => (f ? { ...f, program: e.target.value } : f))}>
                <option value="">{t("选一个算法或模板")}</option>
                {progs.map(([k, v]) => <option key={k} value={k}>{v}</option>)}
              </select>
              <div style={{ display: "flex", gap: 12, flexWrap: "wrap", fontSize: 13.5, alignItems: "center" }}>
                {Object.keys(DS_NAME).map((k) => {
                  const on = form.sets.includes(k);
                  return <label key={k} style={{ display: "flex", alignItems: "center", gap: 6, cursor: "pointer" }}>
                    <input type="checkbox" checked={on} onChange={() => setForm((f) => (f ? { ...f, sets: on ? f.sets.filter((x) => x !== k) : [...f.sets, k] } : f))} />
                    {t(DS_NAME[k])}</label>;
                })}
                <select className="qs-input" style={sel} value={form.src} aria-label={t("数据用哪一份")}
                  onChange={(e) => setForm((f) => (f ? { ...f, src: e.target.value } : f))}>
                  <option value="live">{t("当时的数据")}</option><option value="snapshot">{t("最近一份快照")}</option>
                </select>
              </div>
              <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
                <select className="qs-input" style={sel} value={form.cadence} aria-label={t("多久一次")}
                  onChange={(e) => setForm((f) => (f ? { ...f, cadence: e.target.value } : f))}>
                  <option value="daily">{t("每天")}</option><option value="weekly">{t("每周")}</option><option value="monthly">{t("每月")}</option>
                </select>
                {form.cadence === "weekly" && <select className="qs-input" style={sel} value={form.weekday} aria-label={t("星期几")}
                  onChange={(e) => setForm((f) => (f ? { ...f, weekday: Number(e.target.value) } : f))}>
                  {WEEK.map((w, i) => <option key={w} value={i}>{t(w)}</option>)}</select>}
                {form.cadence === "monthly" && <select className="qs-input" style={sel} value={form.monthday} aria-label={t("几号")}
                  onChange={(e) => setForm((f) => (f ? { ...f, monthday: Number(e.target.value) } : f))}>
                  {Array.from({ length: 31 }, (_, i) => i + 1).map((d) => <option key={d} value={d}>{d} {t("号")}</option>)}</select>}
                <select className="qs-input" style={sel} value={form.hour} aria-label={t("几点")}
                  onChange={(e) => setForm((f) => (f ? { ...f, hour: Number(e.target.value) } : f))}>
                  {Array.from({ length: 24 }, (_, i) => i).map((h) => <option key={h} value={h}>{String(h).padStart(2, "0")}:00</option>)}</select>
              </div>
              <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
                <QsBtn sm kind="pri" disabled={busy === "new"} onClick={() => void save()}>{t("确认并锁定")}</QsBtn>
                <QsBtn sm disabled={busy === "new"} onClick={() => setForm(null)}>{t("取消")}</QsBtn>
              </div>
              <div className="qs-note">{t("确认时要再验一次身份。程序会按指纹锁定：算法换了版本或模板升级后，定时会先停下来等你重新确认，绝不悄悄换程序跑。")}</div>
            </div>
          )}
          {data?.can_create && !items.length && !form && <div className="qs-note">{t("还没有定时重算。")}</div>}
          {items.map((x, i) => (
            <QsRow key={x.id} i={i} first={i === 0} title={x.name}
              tag={x.status === "active" ? <QsPill tone="ok">{t("运行中")}</QsPill> : <QsPill tone="acc">{t("已暂停")}</QsPill>}
              desc={[when(x), x.inputs.map(dsLabel).join("、"), x.owner ? `${t("设的人")}：${x.owner}` : "",
                x.status === "active" && x.next_run_at ? `${t("下次")} ${new Date(x.next_run_at * 1000).toLocaleString()}` : ""].filter(Boolean).join(" · ")}
              why={[x.status !== "active" && x.paused_reason ? `${t("暂停原因")}：${td(x.paused_reason)}` : "",
                x.last_status ? `${t(LAST[x.last_status] || "上次")}${x.last_summary ? `：${x.last_summary}` : ""}` : ""].filter(Boolean).join(" · ") || undefined}
              right={x.can_manage ? <span style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                {x.mine && x.status === "active" && <QsBtn sm disabled={!!busy} onClick={() => void act(x, "run-now")}>{t("现在跑一次")}</QsBtn>}
                {x.status === "active" ? <QsBtn sm disabled={!!busy} onClick={() => void act(x, "pause")}>{t("暂停")}</QsBtn>
                  : x.mine && <QsBtn sm disabled={!!busy} onClick={() => void act(x, "resume")}>{t("恢复")}</QsBtn>}
                <QsBtn sm kind="danger" disabled={!!busy} onClick={() => void act(x, "delete")}>{t("删除")}</QsBtn>
              </span> : undefined}>
              {(x.last_files || []).length > 0 && (
                <div style={{ display: "flex", gap: 6, flexWrap: "wrap", padding: "6px 0 2px" }}>
                  {x.last_files.filter((f: any) => f.id).map((f: any) => (
                    <RefAtt key={f.id} att={{ name: f.name, mime: f.mime, ref: f }}
                      chip={{ fontSize: 12.5, color: "#6b6880", background: "#f7f6fa", borderRadius: 10, padding: "5px 9px" }}
                      link={{ fontSize: 13, color: "#6d28d9", background: "#f3efff", border: "1px solid #6d28d933", borderRadius: 10, padding: "6px 10px", display: "inline-flex", alignItems: "center", gap: 6 }}
                      img={{ maxWidth: 200, maxHeight: 200, borderRadius: 10, display: "block" }} sub={{ color: "#8a8799", fontSize: 12 }} />
                  ))}
                </div>
              )}
            </QsRow>
          ))}
        </>
      )}
    </QsCard>
  );
}

// ── 数据快照──────────────────────────────────────────────────────
type Snap = { id: number; dataset: string; period: string; date: string; rows: number; fingerprint: string; expires_at: number | null };
const DEMO_SNAPS: Snap[] = [
  { id: 2, dataset: "inventory", period: "daily", date: new Date().toISOString().slice(0, 10), rows: 312, fingerprint: "9f2c1a7d03be", expires_at: null },
  { id: 1, dataset: "orders", period: "monthly", date: "2026-10-31", rows: 1840, fingerprint: "41d0aa52c9e8", expires_at: null },
];

function Snapshots({ demo, notify }: { demo?: boolean; notify: (m: string) => void }) {
  const { data, st, err, load, setSt } = useLoad<any>(() => api.computeSnapshots(),
    { items: DEMO_SNAPS, enabled: true, key_on: true, keep_days: { daily: 62, monthly: 1100 }, is_boss: true }, demo);
  const [checking, setChecking] = useState(false);
  const [check, setCheck] = useState<any>(null);
  const items: Snap[] = data?.items || [];
  const fail = (e: any) => { if (!e?.cancelled) notify(td(String(e?.detail || "")) || t("操作没成功，请稍后再试")); };
  const verify = async () => {
    if (demo) { setCheck({ ok: true, checked: items.length, problems: [] }); return; }
    if (checking) return;
    setChecking(true);
    try { setCheck(await api.computeSnapshotsVerify()); } catch (e: any) { fail(e); } finally { setChecking(false); }
  };
  const csv = async (x: Snap) => {
    if (demo) { notify(t("演示模式下不会真的执行")); return; }
    try { await api.computeSnapshotCsv(x.id, `snapshot_${x.dataset}_${x.date}.csv`); } catch (e: any) { fail(e); }
  };
  const toggle = async () => {
    if (demo) { notify(t("演示模式下不会真的执行")); return; }
    try { await api.setFlag("FF_DATA_SNAPSHOTS", !data?.enabled); await load(); } catch (e: any) { fail(e); }
  };
  // D3-3：删快照（只老板·要再验身）——先看会删几份、确认后才删；每次删除都留记录
  const [delFrom, setDelFrom] = useState("");
  const [delTo, setDelTo] = useState("");
  const [delName, setDelName] = useState("");
  const [busy, setBusy] = useState(false);
  const delRange = async () => {
    if (demo) { notify(t("演示模式下不会真的执行")); return; }
    const a = delFrom.trim(), b = (delTo.trim() || delFrom.trim());
    if (!a || busy) return;
    setBusy(true);
    try {
      const pv = (await api.computeSnapshotsDelete({ date_from: a, date_to: b }))?.preview || {};
      if (!pv.count) { notify(t("这一段里没有快照。")); return; }
      if (!(await uiConfirm(tf("{a} 到 {b} 共有 {n} 份快照，删掉后找不回来（会留一条删除记录）。确定删除吗？", { a, b, n: pv.count })))) return;
      const r = await api.computeSnapshotsDelete({ date_from: a, date_to: b, confirm: true, expect: pv.count });
      notify(tf("已删除 {n} 份快照", { n: r?.deleted ?? 0 }));
      setCheck(null); await load();
    } catch (e: any) { fail(e); } finally { setBusy(false); }
  };
  const delCustomer = async () => {
    if (demo) { notify(t("演示模式下不会真的执行")); return; }
    const name = delName.trim();
    if (!name || busy) return;
    setBusy(true);
    try {
      const pv = (await api.computeSnapshotsEraseCustomer({ name }))?.preview || {};
      const total = Number(pv.count || 0) + Number(pv.unreadable || 0);
      if (!total) { notify(t("没有找到含这位客户的快照（名称要和系统里的完全一样）。")); return; }
      const extra = pv.unreadable ? tf("（其中 {m} 份解不开、没法确认，会一起删）", { m: pv.unreadable }) : "";
      if (!(await uiConfirm(tf("含这位客户的快照共 {n} 份（{a} 到 {b}）{x}，会整份删除、找不回来——那几天别的客户的历史数字也一起没了。系统里这位客户的资料如果还在，之后新存的快照里还会有。确定删除吗？",
        { n: total, a: pv.from || "", b: pv.to || "", x: extra })))) return;
      const r = await api.computeSnapshotsEraseCustomer({ name, confirm: true, expect: total });
      notify(tf("已删除 {n} 份快照", { n: r?.deleted ?? 0 }));
      setDelName(""); setCheck(null); await load();
    } catch (e: any) { fail(e); } finally { setBusy(false); }
  };
  const erasures: any[] = data?.erasures || [];
  return (
    <QsCard title={t("数据快照")} sub={t("每天凌晨把库存、客户、订单、价格各存一份不能改的副本，每月 1 号另存一份月末快照；查历史数字时让 Atlas 用某天的快照算")}
      action={st === "ok" ? <QsBtn sm disabled={checking} onClick={() => void verify()}>{checking ? t("请稍候…") : t("检查有没有被改过")}</QsBtn> : undefined}>
      {st !== "ok" ? <Status st={st} err={err} retry={() => { setSt("loading"); void load(); }} old="需要升级服务端后才能使用分析工具" /> : (
        <>
          <div className="qs-note" style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
            <span>{!data?.key_on ? t("这台服务器没开加密钥匙：快照里有客户名单和经营数字，没钥匙就不存。")
              : data?.enabled ? `${t("数据快照已打开")} · ${t("每天的留")} ${tn(data?.keep_days?.daily, "天")} · ${t("月末的留")} ${tn(data?.keep_days?.monthly, "天")}`
              : t("数据快照关着：不存新的（已存的照常能查，到期自动删）")}</span>
            {data?.is_boss && data?.key_on && <QsBtn sm onClick={() => void toggle()}>{data?.enabled ? t("关闭") : t("打开")}</QsBtn>}
          </div>
          {check && (
            <div className="qs-note" style={{ color: check.ok ? "var(--qs-ok, #15803d)" : "var(--qs-warn)" }}>
              {check.ok ? `${t("检查过")} ${check.checked} ${t("份，没有被改过、也没有缺")}` : (check.problems || []).map((p: string) => td(p)).join("；")}
              {check.erased ? ` · ${tf("另有 {n} 份是老板删除的（有删除记录）", { n: check.erased })}` : ""}
            </div>
          )}
          {!items.length ? <div className="qs-note">{t("还没有快照。")}</div>
            : items.map((x, i) => (
              <QsRow key={x.id} i={i} first={i === 0} title={`${x.date} · ${t(DS_NAME[x.dataset] || x.dataset)}`}
                tag={x.period === "monthly" ? <QsPill tone="acc">{t("月末快照")}</QsPill> : undefined}
                desc={`${x.rows} ${t("行")} · ${t("指纹")} ${x.fingerprint}`}
                why={`${t("在对话里说「用")} ${x.date} ${t("的快照算……」，或让 Atlas 用")} snapshot:${x.date}:${x.dataset}`}
                right={<QsBtn sm onClick={() => void csv(x)}>{t("下载 CSV")}</QsBtn>} />
            ))}
          <div className="qs-note">{t("快照加密保存，数据库里不能改；只有老板能删，每次删除都留记录；下载和删除都要再验一次身份。受管制品类的价格在快照里本来就是空的。")}</div>
          {data?.is_boss && (
            <div style={{ marginTop: 12, paddingTop: 12, borderTop: "1px solid var(--qs-line, #ece9f3)" }}>
              <div style={{ fontSize: 13, color: "#2a2733", marginBottom: 6 }}>{t("删除快照")}</div>
              <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center" }}>
                <input className="qs-input" type="date" value={delFrom} aria-label={t("开始日期")} onChange={(e) => setDelFrom(e.target.value)} />
                <span className="qs-note" style={{ margin: 0 }}>{t("到")}</span>
                <input className="qs-input" type="date" value={delTo} aria-label={t("结束日期")} onChange={(e) => setDelTo(e.target.value)} />
                <QsBtn sm disabled={busy || !delFrom} onClick={() => void delRange()}>{busy ? t("请稍候…") : t("删除这一段的快照")}</QsBtn>
              </div>
              <div className="qs-note">{t("只填开始日期 = 只删那一天。删之前会先告诉你有几份。")}</div>
              <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center", marginTop: 8 }}>
                <input className="qs-input" style={{ flex: "1 1 220px" }} value={delName} maxLength={200}
                  placeholder={t("客户名称（和系统里的完全一样）")} aria-label={t("客户名称")} onChange={(e) => setDelName(e.target.value)} />
                <QsBtn sm disabled={busy || delName.trim().length < 2} onClick={() => void delCustomer()}>{busy ? t("请稍候…") : t("删除含这位客户的快照")}</QsBtn>
              </div>
              <div className="qs-note">{t("客户要求删除个人信息时用：含这位客户的快照会整份删掉（不是只抹掉他那几行），名称不会留在任何记录里。")}</div>
            </div>
          )}
          {erasures.length > 0 && (
            <div className="qs-note" style={{ marginTop: 8 }}>
              <div style={{ color: "#2a2733", marginBottom: 2 }}>{t("删除记录")}</div>
              {erasures.slice(0, 10).map((x: any, i: number) => (
                <div key={x.batch || i}>
                  {x.at ? new Date(x.at * 1000).toLocaleString() : ""} · {x.reason === "privacy" ? t("按客户要求删除") : t("老板删除")} · {tf("{n} 份", { n: x.count })}（{x.from === x.to ? x.from : `${x.from} ~ ${x.to}`}）
                </div>
              ))}
            </div>
          )}
        </>
      )}
    </QsCard>
  );
}

// ── 计算设置（老板·企业开关·走现有 /api/dashboard/flags·改要再验身）────────────────────────────
const SETTING_FLAGS: Array<[string, string, string]> = [
  ["FF_COMPUTE_MASK_DEFAULT", "导出的表默认打码", "开了以后，AI 同事算出的表格和程序输出里，手机号、身份证号一律打码；不开时用户说要打码才打"],
];

function Settings({ demo, notify }: { demo?: boolean; notify: (m: string) => void }) {
  const { data, st, err, load, setSt } = useLoad<any>(() => api.flags(), { flags: { FF_COMPUTE_MASK_DEFAULT: false } }, demo);
  const flip = async (k: string) => {
    if (demo) { notify(t("演示模式下不会真的执行")); return; }
    try { await api.setFlag(k, !data?.flags?.[k]); await load(); }
    catch (e: any) { if (!e?.cancelled) notify(td(String(e?.detail || "")) || t("操作没成功，请稍后再试")); }
  };
  return (
    <QsCard title={t("计算设置")} sub={t("只有老板能改；改的时候要再验一次身份")}>
      {st !== "ok" ? <Status st={st} err={err} retry={() => { setSt("loading"); void load(); }} old="需要升级服务端后才能使用分析工具" />
        : SETTING_FLAGS.map(([k, title, desc], i) => (
          <QsRow key={k} i={i} first={i === 0} title={t(title)} desc={t(desc)}
            right={<QsSwitch on={!!data?.flags?.[k]} onChange={() => void flip(k)} label={t(title)} />} />
        ))}
    </QsCard>
  );
}

export default function ComputeHub({ demo, notify, narrow, isBoss }: { demo?: boolean; notify: (m: string) => void; narrow?: boolean; isBoss?: boolean }) {
  useLang();
  const [tab, setTab] = useState<Tab>("tpl");
  return (
    <div className={`qs qs-page${narrow ? " qs-one" : ""}`}>
      <section className="qs-hero qs-in" aria-label={t("分析工具")}>
        <div className="qs-hero-main">
          <div style={{ minWidth: 0 }}>
            <div className="qs-hero-tt">{t("分析工具")}</div>
            <div className="qs-hero-sub">{t("AI 同事在隔离环境里写程序算数：常用分析有现成模板，指标按公司口径算。")}</div>
          </div>
        </div>
        <div className="qs-hero-side">
          <SegSlide size="sm" value={tab} onChange={setTab} label={t("分析工具")}
            options={[["tpl", t("预置模板")], ["metric", t("公司口径")], ["algo", t("算法库")], ["sched", t("定时重算")], ["snap", t("数据快照")],
              ["mine", t("我的计算记录")]]} />
        </div>
      </section>
      {tab === "tpl" && <Templates demo={demo} />}
      {tab === "tpl" && (isBoss || demo) && <Settings demo={demo} notify={notify} />}
      {tab === "metric" && <Metrics demo={demo} notify={notify} />}
      {tab === "algo" && <Algos demo={demo} notify={notify} />}
      {tab === "sched" && <Schedules demo={demo} notify={notify} />}
      {tab === "snap" && <Snapshots demo={demo} notify={notify} />}
      {tab === "mine" && <ComputeRuns demo={demo} notify={notify} mine />}
    </div>
  );
}
