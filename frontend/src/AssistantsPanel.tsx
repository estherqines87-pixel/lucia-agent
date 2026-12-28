// 「助手与自动化 › 专项小助手」。后端 poc_pharma/assistants_api.py（shared/custom_assistants）。老板：建 / 改 / 停用 /
// 删除助手——挂哪些资料、哪些能力（只能从现有同事的能力里挑）、除老板外谁能用；员工：只看到自己能用的助手，点「对话」直
// 接问。对话走对话中枢同一条路（积分 / 权限 / 价格红线 / 审批照旧）。也可以在对话里对 Nova 或 Esther 说「建一个报销助手，
// 挂报销制度」→ 弹确认卡。
import { useCallback, useEffect, useRef, useState } from "react";
import { bizApi } from "./bizApi";
import { t, td, tDemo, useLang } from "./i18n";
import { uiConfirm } from "./confirm";
import AiNote from "./AiNote";
import { LoadFail, loadErrMsg } from "./panelState";
import { QsBtn, QsCard, QsPill, QsRow, QsSkelRow } from "./SysUI";
import type { PanelProps } from "./BizHub";

type Cat = { key: string; name: string; desc: string; hosts: string[] };
type Asst = { id: number; status: string; name: string; purpose: string; purpose_flagged?: boolean; host: string; host_name: string;
  groups: string[]; tools?: string[]; kb_mode: string; kb_sources?: string[]; roles?: string[] };
type Msg = { who: "me" | "ai"; text: string; atts?: Array<{ name: string; mime?: string; b64?: string }> };

const KB_MODE: Array<[string, string]> = [["none", "不挂资料"], ["all", "全部资料"], ["selected", "挑几份资料"]];
const ROLE_CN: Record<string, string> = { manager: "经理", sales: "销售", ops: "运营", default: "只读" };
const EMPTY = { name: "", purpose: "", groups: [] as string[], kb_mode: "all", kb_sources: [] as string[], roles: [] as string[] };
const DEMO = { enabled: true, is_boss: true, items: [
  { id: 1, status: "active", name: "报销助手", purpose: "回答员工报销标准、流程和单据要求", host: "client", host_name: "Iris",
    groups: ["kb"], kb_mode: "selected", kb_sources: ["报销制度.pdf"], roles: ["sales", "ops"] },
], catalog: [{ key: "kb", name: "查公司资料", desc: "在挂的资料里查找、回答", hosts: ["client", "sales", "cockpit"] }],
  kb_files: ["报销制度.pdf", "员工手册.docx"], roles: [] };

export default function AssistantsPanel({ demo, notify, role }: PanelProps) {
  useLang();
  const [d, setD] = useState<any>(null);
  const [ls, setLs] = useState<"loading" | "ok" | "old" | "err">(demo ? "ok" : "loading");
  const [err, setErr] = useState("");
  const [edit, setEdit] = useState<(typeof EMPTY & { id?: number }) | null>(null);
  const [busy, setBusy] = useState(false);
  const [chat, setChat] = useState<Asst | null>(null);
  const boss = role === "boss";

  const load = useCallback(async () => {
    if (demo) { setD(tDemo(DEMO)); setLs("ok"); return; }   // E5-3：演示数据跟界面语言（只查词典·真实数据不经过）
    try { setD(await bizApi.assistants()); setLs("ok"); }
    catch (e: any) { setD(null); setLs(e?.status === 404 ? "old" : "err"); setErr(loadErrMsg(e)); }
  }, [demo]);
  useEffect(() => { void load(); }, [load]);

  const cat: Cat[] = d?.catalog || [];
  const catName = (k: string) => (cat.find((c) => c.key === k)?.name) || k;
  const save = async () => {
    if (!edit || busy) return;
    if (demo) { notify(t("演示模式下不会真的执行")); return; }
    setBusy(true);
    try {
      const body = { name: edit.name, purpose: edit.purpose, groups: edit.groups, kb_mode: edit.kb_mode,
        kb_sources: edit.kb_sources, roles: edit.roles };
      if (edit.id) await bizApi.assistantUpdate(edit.id, body); else await bizApi.assistantCreate(body);
      notify(t("已保存")); setEdit(null); await load();
    } catch (e: any) { notify(td(String(e?.detail || "")) || t("保存失败")); }
    finally { setBusy(false); }
  };
  const flip = async (a: Asst) => {
    if (demo) { notify(t("演示模式下不会真的执行")); return; }
    try { await bizApi.assistantStatus(a.id, a.status === "active" ? "disabled" : "active"); await load(); }
    catch (e: any) { notify(td(String(e?.detail || "")) || t("操作没成功，请稍后再试")); }
  };
  const del = async (a: Asst) => {
    if (!(await uiConfirm(t("删除这个专项助手？已有的对话记录不受影响。")))) return;
    if (demo) { notify(t("演示模式下不会真的执行")); return; }
    try { await bizApi.assistantDelete(a.id); await load(); }
    catch (e: any) { notify(td(String(e?.detail || "")) || t("操作没成功，请稍后再试")); }
  };
  const toggle = (arr: string[], k: string) => (arr.includes(k) ? arr.filter((x) => x !== k) : [...arr, k]);

  const items: Asst[] = d?.items || [];
  return (<>
    <QsCard title={t("专项小助手")} sub={t("挂上指定资料和能力，专门回答一类问题；权限、价格红线、审批照旧")}
      action={boss && d?.enabled && !edit ? <QsBtn kind="pri" sm onClick={() => setEdit({ ...EMPTY })}>{t("新建助手")}</QsBtn> : undefined}>
      {ls === "loading" ? [0, 1].map((i) => <QsSkelRow key={i} i={i} />)
        : ls === "old" ? <div className="qs-note">{t("需要升级服务端后才能使用专项小助手")}</div>
        : ls === "err" ? <LoadFail msg={err} onRetry={() => { setLs("loading"); void load(); }} color="var(--qs-warn)" />
        : <>
          {!d?.enabled && <div className="qs-note">{t("专项小助手功能已关闭（老板可在「助手与自动化」页打开）")}</div>}
          {boss && <div className="qs-note">{t("也可以直接对 Nova 或 Esther 说：「建一个报销助手，挂报销制度，销售和运营能用」。")}</div>}
          {!items.length ? <div className="qs-note">{boss ? t("还没有建专项助手。") : t("老板还没有给你开专项助手。")}</div>
            : items.map((a, i) => (
              <QsRow key={a.id} i={i} first={i === 0} title={a.name}
                tag={<>{" "}<QsPill tone={a.status === "active" ? "ok" : "off"}>{a.status === "active" ? t("使用中") : t("已停用")}</QsPill></>}
                desc={[a.purpose ? td(a.purpose).slice(0, 80) : "", a.groups.map((g) => t(catName(g))).join("、")].filter(Boolean).join(" · ")}
                why={boss ? `${t("托管")}：${a.host_name} · ${t("谁能用")}：${[t("老板"), ...(a.roles || []).map((r) => t(ROLE_CN[r] || r))].join("、")}`
                  + (a.purpose_flagged ? ` · ${t("职责说明里有像指令注入的话，已自动中和")}` : "") : undefined}
                right={<span style={{ display: "inline-flex", gap: 6, flexWrap: "wrap" }}>
                  {a.status === "active" && d?.enabled && <QsBtn sm kind="pri" onClick={() => setChat(a)}>{t("对话")}</QsBtn>}
                  {boss && <QsBtn sm onClick={() => setEdit({ id: a.id, name: a.name, purpose: a.purpose, groups: a.groups.filter((g) => g !== "kb"),
                    kb_mode: a.kb_mode, kb_sources: a.kb_sources || [], roles: a.roles || [] })}>{t("编辑")}</QsBtn>}
                  {boss && <QsBtn sm onClick={() => flip(a)}>{a.status === "active" ? t("停用") : t("启用")}</QsBtn>}
                  {boss && <QsBtn sm kind="danger" onClick={() => del(a)}>{t("删除")}</QsBtn>}
                </span>} />
            ))}
        </>}
    </QsCard>
    {edit && boss && (
      <QsCard title={edit.id ? t("编辑专项助手") : t("新建专项助手")}>
        <div style={{ display: "grid", gap: 12 }}>
          <label style={{ display: "grid", gap: 4 }}><span>{t("名字")}</span>
            <input className="qs-input" maxLength={20} value={edit.name} placeholder={t("例如：报销助手")}
              onChange={(e) => setEdit({ ...edit, name: e.target.value })} /></label>
          <label style={{ display: "grid", gap: 4 }}><span>{t("职责说明（管什么、怎么答）")}</span>
            <textarea className="qs-input" style={{ height: 90, padding: 10 }} maxLength={1500} value={edit.purpose}
              placeholder={t("例如：回答员工关于报销标准、流程和单据要求的问题，答不了的请对方找财务")}
              onChange={(e) => setEdit({ ...edit, purpose: e.target.value })} /></label>
          <div style={{ display: "grid", gap: 6 }}><span>{t("资料")}</span>
            <div className="qs-seg">{KB_MODE.map(([k, lb]) => (
              <button key={k} type="button" className={edit.kb_mode === k ? "on" : ""} onClick={() => setEdit({ ...edit, kb_mode: k })}>{t(lb)}</button>))}</div>
            {edit.kb_mode === "selected" && (
              <div style={{ display: "flex", flexWrap: "wrap", gap: 8 }}>
                {(d?.kb_files || []).length ? (d.kb_files as string[]).map((f) => (
                  <label key={f} style={{ display: "inline-flex", gap: 4, alignItems: "center", fontSize: 13 }}>
                    <input type="checkbox" checked={edit.kb_sources.includes(f)} onChange={() => setEdit({ ...edit, kb_sources: toggle(edit.kb_sources, f) })} />{f}
                  </label>)) : <span className="qs-note">{t("知识库里还没有资料")}</span>}
              </div>)}
          </div>
          <div style={{ display: "grid", gap: 6 }}><span>{t("能力（只能挑同一位同事的能力）")}</span>
            <div style={{ display: "flex", flexWrap: "wrap", gap: 10 }}>
              {cat.filter((c) => c.key !== "kb").map((c) => (
                <label key={c.key} title={td(c.desc)} style={{ display: "inline-flex", gap: 4, alignItems: "center", fontSize: 13 }}>
                  <input type="checkbox" checked={edit.groups.includes(c.key)} onChange={() => setEdit({ ...edit, groups: toggle(edit.groups, c.key) })} />{t(c.name)}
                </label>))}
            </div>
          </div>
          <div style={{ display: "grid", gap: 6 }}><span>{t("除老板外谁能用")}</span>
            <div style={{ display: "flex", flexWrap: "wrap", gap: 10 }}>
              {Object.keys(ROLE_CN).map((r) => (
                <label key={r} style={{ display: "inline-flex", gap: 4, alignItems: "center", fontSize: 13 }}>
                  <input type="checkbox" checked={edit.roles.includes(r)} onChange={() => setEdit({ ...edit, roles: toggle(edit.roles, r) })} />{t(ROLE_CN[r])}
                </label>))}
            </div>
          </div>
          <div style={{ display: "flex", gap: 8 }}>
            <QsBtn kind="pri" disabled={busy || !edit.name.trim()} onClick={save}>{t("保存")}</QsBtn>
            <QsBtn onClick={() => setEdit(null)}>{t("取消")}</QsBtn>
          </div>
        </div>
      </QsCard>)}
    {chat && <AssistantChat a={chat} demo={demo} notify={notify} onClose={() => setChat(null)} />}
  </>);
}

function AssistantChat({ a, demo, notify, onClose }: { a: Asst; demo?: boolean; notify: (m: string) => void; onClose: () => void }) {
  useLang();
  const [msgs, setMsgs] = useState<Msg[]>([]);
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const conv = useRef("");
  const send = async () => {
    const q = text.trim();
    if (!q || busy) return;
    setText(""); setMsgs((m) => [...m, { who: "me", text: q }]);
    if (demo) { setMsgs((m) => [...m, { who: "ai", text: t("演示模式下不会真的执行") }]); return; }
    setBusy(true);
    try {
      const r: any = await bizApi.assistantAsk(a.id, q, conv.current);
      if (r?.conv) conv.current = String(r.conv);
      setMsgs((m) => [...m, { who: "ai", text: String(r?.reply || ""), atts: (r?.attachments || []).filter((x: any) => x?.b64) }]);
    } catch (e: any) { notify(td(String(e?.detail || "")) || t("发送失败，请稍后再试")); }
    finally { setBusy(false); }
  };
  return (
    <QsCard title={`${t("对话")} · ${a.name}`} action={<QsBtn sm onClick={onClose}>{t("关闭")}</QsBtn>}>
      <div style={{ display: "grid", gap: 10, maxHeight: 420, overflowY: "auto", padding: "4px 0" }}>
        {!msgs.length && <div className="qs-note">{a.purpose ? td(a.purpose) : t("问我和这个助手职责相关的问题")}</div>}
        {msgs.map((m, i) => (
          <div key={i} style={{ justifySelf: m.who === "me" ? "end" : "start", maxWidth: "88%", whiteSpace: "pre-wrap", fontSize: 14,
            background: m.who === "me" ? "var(--qs-acc-soft)" : "#f6f5f9", borderRadius: 12, padding: "8px 12px" }}>
            {m.text}
            {(m.atts || []).map((f, j) => (
              <div key={j}><a download={f.name} href={`data:${f.mime || "application/octet-stream"};base64,${f.b64}`}>{f.name}</a></div>))}
          </div>))}
        {busy && <div className="qs-note">{t("正在想…")}</div>}
      </div>
      <div style={{ display: "flex", gap: 8, marginTop: 10 }}>
        <input className="qs-input" style={{ flex: 1 }} value={text} placeholder={t("输入问题，回车发送")} maxLength={4000}
          onChange={(e) => setText(e.target.value)} onKeyDown={(e) => { if (e.key === "Enter" && !e.nativeEvent.isComposing) void send(); }} />
        <QsBtn kind="pri" disabled={busy || !text.trim()} onClick={send}>{t("发送")}</QsBtn>
      </div>
      <AiNote color="var(--qs-ink3)" style={{ marginTop: 6 }} />
    </QsCard>
  );
}
