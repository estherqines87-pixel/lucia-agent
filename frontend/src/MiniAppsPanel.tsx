// 「助手与自动化 › 小应用」。后端 poc_pharma/mini_apps_api.py（shared/mini_apps）。巡检表、报名表、简单审批：一句话生成
// → 预览修改 → 保存；员工在这里填写，审批人在这里批。只是一段数据描述（字段 + 审批步骤），只在 Lucia 里打开和使用，不能
// 导出成单独的应用。
import { useCallback, useEffect, useState } from "react";
import { bizApi } from "./bizApi";
import { t, td, useLang, tn } from "./i18n";
import { uiConfirm, uiConfirmNote } from "./confirm";
import { LoadFail, loadErrMsg } from "./panelState";
import { QsBtn, QsCard, QsPill, QsRow, QsSkelRow } from "./SysUI";
import type { PanelProps } from "./BizHub";

type Field = { key?: string; label: string; type: string; required?: boolean; options?: string[] };
type Step = { name?: string; approver: any };
type App = { id: number; status: string; name: string; kind: string; desc: string; fields: Field[]; steps: Step[]; roles: string[] };
type Rec = { id: number; status: string; app_name: string; values: Record<string, any>; by_name: string; step_name: string; created_at: string };
const KIND_CN: Record<string, string> = { form: "表单", checklist: "检查表", approval: "审批" };
const TYPE_CN: Record<string, string> = { text: "文字", textarea: "多行文字", number: "数字", date: "日期", select: "单选", multi: "多选",
  checkbox: "是 / 否", check: "检查项（正常 / 异常）" };
const AP_CN: Record<string, string> = { manager: "经理", boss: "老板", submitter_manager: "上级" };
const REC_ST: Record<string, [string, "ok" | "acc" | "bad" | "off"]> = { done: ["已提交", "ok"], pending: ["审批中", "acc"],
  approved: ["已通过", "ok"], rejected: ["已驳回", "bad"] };
const ROLE_CN: Record<string, string> = { manager: "经理", sales: "销售", ops: "运营", default: "只读" };
const EMPTY: App = { id: 0, status: "active", name: "", kind: "form", desc: "", fields: [{ label: "", type: "text" }], steps: [], roles: [] };
const DEMO_APPS: App[] = [{ id: 1, status: "active", name: "门店巡检表", kind: "checklist", desc: "每天开店前检查",
  fields: [{ key: "f1", label: "灯光", type: "check" }, { key: "f2", label: "卫生", type: "check" }], steps: [], roles: [] }];

const apKey = (a: any) => (a?.type === "role" ? a.role : a?.type === "submitter_manager" ? "submitter_manager" : "boss");

export default function MiniAppsPanel({ demo, notify }: PanelProps) {
  useLang();
  const [d, setD] = useState<any>(null);
  const [ls, setLs] = useState<"loading" | "ok" | "old" | "err">(demo ? "ok" : "loading");
  const [err, setErr] = useState("");
  const [inbox, setInbox] = useState<Rec[]>([]);
  const [edit, setEdit] = useState<App | null>(null);
  const [fill, setFill] = useState<App | null>(null);
  const [recs, setRecs] = useState<{ app: App; items: Rec[] } | null>(null);
  const [sentence, setSentence] = useState("");
  const [busy, setBusy] = useState(false);
  const load = useCallback(async () => {
    if (demo) { setD({ enabled: true, items: DEMO_APPS, can_build: true }); setLs("ok"); return; }
    try {
      const [a, b] = await Promise.all([bizApi.miniApps(), bizApi.miniInbox()]);
      setD(a); setInbox(b?.items || []); setLs("ok");
    } catch (e: any) { setD(null); setLs(e?.status === 404 ? "old" : "err"); setErr(loadErrMsg(e)); }
  }, [demo]);
  useEffect(() => { void load(); }, [load]);
  const act = async (fn: () => Promise<any>, ok?: string, after?: (r: any) => void) => {
    if (demo) { notify(t("演示模式下不会真的执行")); return; }
    if (busy) return;
    setBusy(true);
    try { const r = await fn(); if (ok) notify(t(ok)); after?.(r); await load(); }
    catch (e: any) { notify(td(String(e?.detail || "")) || t("操作没成功，请稍后再试")); }
    finally { setBusy(false); }
  };
  const items: App[] = d?.items || [];
  const showRecs = async (a: App) => {
    if (demo) { setRecs({ app: a, items: [] }); return; }
    try { const r: any = await bizApi.miniRecords(a.id); setRecs({ app: a, items: r?.items || [] }); }
    catch (e: any) { notify(td(String(e?.detail || "")) || t("暂时读不到，请稍后再试")); }
  };
  const valText = (a: App, r: Rec) => a.fields.map((f) => {
    const v = r.values[f.key || ""];
    if (v === undefined) return "";
    const s = f.type === "check" ? `${v?.state === "ok" ? t("正常") : t("异常")}${v?.note ? `（${td(v.note)}）` : ""}`
      : f.type === "checkbox" ? (v ? t("是") : t("否")) : Array.isArray(v) ? v.join("、") : String(v);
    return `${td(f.label)}：${s}`;
  }).filter(Boolean).join(" · ");

  return (<>
    <QsCard title={t("小应用")} sub={t("巡检表、报名表、简单审批——只在 Lucia 里用，数据存在本公司")}
      action={d?.can_build && d?.enabled && !edit ? <QsBtn kind="pri" sm onClick={() => setEdit({ ...EMPTY })}>{t("新建小应用")}</QsBtn> : undefined}>
      {ls === "loading" ? [0, 1].map((i) => <QsSkelRow key={i} i={i} />)
        : ls === "old" ? <div className="qs-note">{t("需要升级服务端后才能使用小应用")}</div>
        : ls === "err" ? <LoadFail msg={err} onRetry={() => { setLs("loading"); void load(); }} color="var(--qs-warn)" />
        : !d?.enabled ? <div className="qs-note">{t("小应用功能已关闭（老板可在「助手与自动化」页打开）")}</div>
        : <>
          {d?.can_build && (
            <div style={{ display: "flex", gap: 8, marginBottom: 8, flexWrap: "wrap" }}>
              <input className="qs-input" style={{ flex: "1 1 220px" }} maxLength={500} value={sentence}
                placeholder={t("用一句话描述，例如：做一个门店巡检表，检查灯光、卫生、货架")} onChange={(e) => setSentence(e.target.value)} />
              <QsBtn disabled={busy || !sentence.trim()} onClick={() => act(() => bizApi.miniDraft(sentence), "", (r) => {
                if (r?.draft) setEdit({ ...EMPTY, ...r.draft, id: 0, status: "active" });
              })}>{t("用一句话生成")}</QsBtn>
            </div>)}
          {!items.length ? <div className="qs-note">{t("还没有小应用。")}</div>
            : items.map((a, i) => (
              <QsRow key={a.id} i={i} first={i === 0} title={a.name}
                tag={<>{" "}<QsPill tone="off">{t(KIND_CN[a.kind] || a.kind)}</QsPill>{a.status !== "active" && <>{" "}<QsPill tone="off">{t("已停用")}</QsPill></>}</>}
                desc={[td(a.desc), `${tn(a.fields.length, "项")}`, a.steps.length ? a.steps.map((s) => td(s.name || "")).join(" → ") : ""].filter(Boolean).join(" · ")}
                right={<span style={{ display: "inline-flex", gap: 6, flexWrap: "wrap" }}>
                  {a.status === "active" && <QsBtn sm kind="pri" onClick={() => setFill(a)}>{t("填写")}</QsBtn>}
                  <QsBtn sm onClick={() => showRecs(a)}>{t("记录")}</QsBtn>
                  {d?.can_build && <QsBtn sm onClick={() => setEdit({ ...a })}>{t("编辑")}</QsBtn>}
                  {d?.can_build && <QsBtn sm onClick={() => act(() => bizApi.miniStatus(a.id, a.status === "active" ? "disabled" : "active"))}>{a.status === "active" ? t("停用") : t("启用")}</QsBtn>}
                  {d?.can_build && <QsBtn sm kind="danger" onClick={async () => { if (await uiConfirm(t("删除这个小应用？已填的记录会留着但看不到入口。"))) await act(() => bizApi.miniDelete(a.id)); }}>{t("删除")}</QsBtn>}
                </span>} />))}
        </>}
    </QsCard>
    {ls === "ok" && inbox.length > 0 && (
      <QsCard title={t("等我审批")}>
        {inbox.map((r, i) => (
          <QsRow key={r.id} i={i} first={i === 0} title={`${td(r.app_name)} · ${r.by_name}`} desc={td(r.step_name || "")}
            right={<span style={{ display: "inline-flex", gap: 6 }}>
              <QsBtn sm kind="pri" disabled={busy} onClick={() => act(() => bizApi.miniDecide(r.id, "approve"), "已批准")}>{t("批准")}</QsBtn>
              <QsBtn sm kind="danger" disabled={busy} onClick={async () => {
                const c = await uiConfirmNote(t("驳回这条？可以写一句原因"), t("原因（可不填）"));
                if (c !== null) await act(() => bizApi.miniDecide(r.id, "reject", c), "已驳回");
              }}>{t("驳回")}</QsBtn>
            </span>} />))}
      </QsCard>)}
    {fill && <FillCard app={fill} demo={demo} notify={notify} onDone={() => { setFill(null); void load(); }} />}
    {recs && (
      <QsCard title={`${t("记录")} · ${recs.app.name}`} action={<QsBtn sm onClick={() => setRecs(null)}>{t("关闭")}</QsBtn>}>
        {!recs.items.length ? <div className="qs-note">{t("还没有记录。")}</div>
          : recs.items.map((r, i) => (
            <QsRow key={r.id} i={i} first={i === 0} title={r.by_name || t("未知")}
              tag={<>{" "}<QsPill tone={(REC_ST[r.status] || REC_ST.done)[1]}>{t((REC_ST[r.status] || REC_ST.done)[0])}</QsPill></>}
              desc={valText(recs.app, r)} />))}
      </QsCard>)}
    {edit && <Builder app={edit} demo={demo} notify={notify} onClose={() => setEdit(null)} onSaved={() => { setEdit(null); void load(); }} />}
  </>);
}

function FillCard({ app, demo, notify, onDone }: { app: App; demo?: boolean; notify: (m: string) => void; onDone: () => void }) {
  useLang();
  const [v, setV] = useState<Record<string, any>>({});
  const [busy, setBusy] = useState(false);
  const put = (k: string, x: any) => setV({ ...v, [k]: x });
  const send = async () => {
    if (demo) { notify(t("演示模式下不会真的执行")); return; }
    setBusy(true);
    try { const r: any = await bizApi.miniSubmit(app.id, v); notify(r?.status === "pending" ? t("已提交，等待审批") : t("已提交")); onDone(); }
    catch (e: any) { notify(td(String(e?.detail || "")) || t("提交失败")); }
    finally { setBusy(false); }
  };
  return (
    <QsCard title={`${t("填写")} · ${app.name}`} action={<QsBtn sm onClick={onDone}>{t("关闭")}</QsBtn>}>
      <div style={{ display: "grid", gap: 10 }}>
        {app.fields.map((f) => {
          const k = f.key || "";
          return (
            <label key={k} style={{ display: "grid", gap: 4, fontSize: 13 }}>
              <span>{td(f.label)}{f.required ? " *" : ""}</span>
              {f.type === "textarea" ? <textarea className="qs-input" style={{ height: 70, padding: 8 }} maxLength={3000} value={v[k] || ""} onChange={(e) => put(k, e.target.value)} />
                : f.type === "number" ? <input className="qs-input" type="number" value={v[k] ?? ""} onChange={(e) => put(k, e.target.value)} />
                : f.type === "date" ? <input className="qs-input" type="date" value={v[k] || ""} onChange={(e) => put(k, e.target.value)} />
                : f.type === "select" ? <select className="qs-input" value={v[k] || ""} onChange={(e) => put(k, e.target.value)}>
                    <option value="">{t("请选择")}</option>{(f.options || []).map((o) => <option key={o} value={o}>{td(o)}</option>)}</select>
                : f.type === "multi" ? <span style={{ display: "flex", gap: 10, flexWrap: "wrap" }}>{(f.options || []).map((o) => (
                    <label key={o} style={{ display: "inline-flex", gap: 4 }}><input type="checkbox" checked={(v[k] || []).includes(o)}
                      onChange={() => put(k, (v[k] || []).includes(o) ? v[k].filter((x: string) => x !== o) : [...(v[k] || []), o])} />{td(o)}</label>))}</span>
                : f.type === "checkbox" ? <input type="checkbox" checked={!!v[k]} onChange={() => put(k, !v[k])} />
                : f.type === "check" ? <span style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center" }}>
                    <span className="qs-seg">{(["ok", "bad"] as const).map((s) => (
                      <button key={s} type="button" className={v[k]?.state === s ? "on" : ""} onClick={() => put(k, { ...(v[k] || {}), state: s })}>{s === "ok" ? t("正常") : t("异常")}</button>))}</span>
                    <input className="qs-input" style={{ flex: "1 1 160px" }} placeholder={t("备注（可不填）")} maxLength={300} value={v[k]?.note || ""}
                      onChange={(e) => put(k, { ...(v[k] || {}), note: e.target.value })} /></span>
                : <input className="qs-input" maxLength={500} value={v[k] || ""} onChange={(e) => put(k, e.target.value)} />}
            </label>);
        })}
        <div><QsBtn kind="pri" disabled={busy} onClick={send}>{t("提交")}</QsBtn></div>
      </div>
    </QsCard>
  );
}

function Builder({ app, demo, notify, onClose, onSaved }: { app: App; demo?: boolean; notify: (m: string) => void; onClose: () => void; onSaved: () => void }) {
  useLang();
  const [a, setA] = useState<App>(app);
  const [busy, setBusy] = useState(false);
  const setField = (i: number, f: Partial<Field>) => setA({ ...a, fields: a.fields.map((x, j) => (j === i ? { ...x, ...f } : x)) });
  const save = async () => {
    if (demo) { notify(t("演示模式下不会真的执行")); return; }
    setBusy(true);
    const body = { name: a.name, kind: a.kind, desc: a.desc, roles: a.roles, fields: a.fields,
      steps: a.kind === "approval" ? a.steps.map((s) => ({ name: s.name, approver: AP_CN[apKey(s.approver)] })) : [] };
    try { if (a.id) await bizApi.miniUpdate(a.id, body); else await bizApi.miniCreate(body); notify(t("已保存")); onSaved(); }
    catch (e: any) { notify(td(String(e?.detail || "")) || t("保存失败")); }
    finally { setBusy(false); }
  };
  return (
    <QsCard title={a.id ? t("编辑小应用") : t("新建小应用")} action={<QsBtn sm onClick={onClose}>{t("取消")}</QsBtn>}>
      <div style={{ display: "grid", gap: 10 }}>
        <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
          <input className="qs-input" style={{ flex: "1 1 160px" }} maxLength={20} placeholder={t("名字")} value={a.name} onChange={(e) => setA({ ...a, name: e.target.value })} />
          <select className="qs-input" value={a.kind} aria-label={t("类型")} onChange={(e) => setA({ ...a, kind: e.target.value })}>
            {Object.entries(KIND_CN).map(([k, v]) => <option key={k} value={k}>{t(v)}</option>)}
          </select>
        </div>
        <input className="qs-input" maxLength={200} placeholder={t("一句话说明（可不填）")} value={a.desc} onChange={(e) => setA({ ...a, desc: e.target.value })} />
        <b style={{ fontSize: 13 }}>{t("要填的字段")}</b>
        {a.fields.map((f, i) => (
          <div key={i} style={{ display: "flex", gap: 6, flexWrap: "wrap", alignItems: "center" }}>
            <input className="qs-input" style={{ flex: "1 1 140px" }} maxLength={30} placeholder={t("字段名")} value={f.label} onChange={(e) => setField(i, { label: e.target.value })} />
            <select className="qs-input" value={f.type} aria-label={t("字段类型")} onChange={(e) => setField(i, { type: e.target.value })}>
              {Object.entries(TYPE_CN).map(([k, v]) => <option key={k} value={k}>{t(v)}</option>)}
            </select>
            {(f.type === "select" || f.type === "multi") && (
              <input className="qs-input" style={{ flex: "1 1 160px" }} placeholder={t("选项，用 / 分开")} defaultValue={(f.options || []).join("/")}
                onBlur={(e) => setField(i, { options: e.target.value.split(/[/、，,]+/).map((x) => x.trim()).filter(Boolean) })} />)}
            <label style={{ display: "inline-flex", gap: 4, fontSize: 13 }}><input type="checkbox" checked={!!f.required} onChange={() => setField(i, { required: !f.required })} />{t("必填")}</label>
            <QsBtn sm kind="danger" onClick={() => setA({ ...a, fields: a.fields.filter((_x, j) => j !== i) })}>{t("删除")}</QsBtn>
          </div>))}
        <div><QsBtn sm disabled={a.fields.length >= 30} onClick={() => setA({ ...a, fields: [...a.fields, { label: "", type: a.kind === "checklist" ? "check" : "text" }] })}>{t("加一个字段")}</QsBtn></div>
        {a.kind === "approval" && <>
          <b style={{ fontSize: 13 }}>{t("审批步骤（按顺序）")}</b>
          {a.steps.map((s, i) => (
            <div key={i} style={{ display: "flex", gap: 6, alignItems: "center" }}>
              <span style={{ fontSize: 13 }}>{i + 1}.</span>
              <select className="qs-input" value={apKey(s.approver)} aria-label={t("审批人")}
                onChange={(e) => setA({ ...a, steps: a.steps.map((x, j) => (j === i ? { name: "", approver: e.target.value === "submitter_manager" ? { type: "submitter_manager" } : { type: "role", role: e.target.value } } : x)) })}>
                {Object.entries(AP_CN).map(([k, v]) => <option key={k} value={k}>{t(v)}</option>)}
              </select>
              <QsBtn sm kind="danger" onClick={() => setA({ ...a, steps: a.steps.filter((_x, j) => j !== i) })}>{t("删除")}</QsBtn>
            </div>))}
          <div><QsBtn sm disabled={a.steps.length >= 5} onClick={() => setA({ ...a, steps: [...a.steps, { approver: { type: "role", role: "manager" } }] })}>{t("加一步审批")}</QsBtn></div>
        </>}
        <div style={{ display: "grid", gap: 6 }}><b style={{ fontSize: 13 }}>{t("谁能填（不选＝全员）")}</b>
          <div style={{ display: "flex", gap: 10, flexWrap: "wrap" }}>{Object.entries(ROLE_CN).map(([k, v]) => (
            <label key={k} style={{ display: "inline-flex", gap: 4, fontSize: 13 }}><input type="checkbox" checked={a.roles.includes(k)}
              onChange={() => setA({ ...a, roles: a.roles.includes(k) ? a.roles.filter((x) => x !== k) : [...a.roles, k] })} />{t(v)}</label>))}</div>
        </div>
        <div className="qs-note">{t("小应用只在 Lucia 里打开和填写，数据存在本公司，不能导出成单独的应用。")}</div>
        <div><QsBtn kind="pri" disabled={busy || !a.name.trim()} onClick={save}>{t("保存")}</QsBtn></div>
      </div>
    </QsCard>
  );
}
