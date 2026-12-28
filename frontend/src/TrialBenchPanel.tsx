// 隔离与演练 ›「试验场」（只老板）：改个人指令、公司说话方式、资料、公司规定之前，先试问几句。同一个问题问两遍——「现在
// 的样子」与「改完的样子」并排看；试问只放行查询（改数据 / 出文件 / 对外发送一律拦下），按积分扣（每次问两遍）。满意了
// 点「正式生效」：调原来的接口（个人指令保存 / 同事性格添加 / 知识库上传），各自的校验照旧。人设本身在服务方那边，这里
// 改不了。
import { useEffect, useState } from "react";
import AiNote from "./AiNote";
import { api, profileApi } from "./api";
import { HABIT_CATEGORY } from "./ColleagueHabits";
import { uiConfirm } from "./confirm";
import { t, td, useLang } from "./i18n";
import { iso } from "./isolationApi";
import { loadErrMsg } from "./panelState";
import { ScanLine } from "./ScanBadge";
import { QsBtn, QsCard } from "./SysUI";

const AGENT_NAME: Record<string, string> = { orchestrator: "Nova（团队）", sales: "Aria（销售）", client: "Iris（客户管家）", cockpit: "Atlas（经营）", secretary: "Esther（秘书）" };
const HABIT_AGENTS: Record<string, string> = { "*": "全体同事", orchestrator: "Nova", sales: "Aria", client: "Iris", cockpit: "Atlas", concierge_in: "Ann", secretary: "Esther" };
const box = { width: "100%", boxSizing: "border-box" as const, borderRadius: 10, border: "1px solid #d9d5e3", padding: "8px 10px", fontFamily: "inherit", fontSize: 13.5, background: "#fff" };
const sel = { height: 32, borderRadius: 8, border: "1px solid #d9d5e3", background: "#fff", padding: "0 8px", fontFamily: "inherit", fontSize: 13 } as const;

export default function TrialBenchPanel({ demo, notify }: { demo?: boolean; notify: (m: string) => void }) {
  useLang();
  const [agent, setAgent] = useState("orchestrator");
  const [q, setQ] = useState("");
  const [pi, setPi] = useState("");
  const [hAgent, setHAgent] = useState("*");
  const [hCat, setHCat] = useState("tone");
  const [hText, setHText] = useState("");
  const [rule, setRule] = useState("");
  const [kbFile, setKbFile] = useState<File | null>(null);
  const [kbText, setKbText] = useState("");
  const [kbScan, setKbScan] = useState<any[]>([]);
  const [busy, setBusy] = useState("");
  const [res, setRes] = useState<any>(null);
  const [off, setOff] = useState(false);
  useEffect(() => { if (!demo) iso.trialInfo().then((r: any) => setOff(!r?.enabled)).catch(() => { /* 读不到就照常显示，提交时后端会说 */ }); }, [demo]);

  const pickKb = async (f: File | null) => {
    setKbFile(f); setKbText(""); setKbScan([]);
    if (!f || demo) return;
    setBusy("kb");
    try {
      const r: any = await api.upload([f]);
      const it = (r?.files || [])[0] || {};
      setKbScan(it.scan ? [it] : []);
      if (it.scan?.blocked) { setKbFile(null); notify(td(String(it.note || "")) || t("这个文件有安全风险，已经拦下，没有打开也没有保存。")); return; }
      setKbText(String(it.derived || "").slice(0, 20000));
      if (!String(it.derived || "").trim()) notify(t("这个文件里没读出文字，试问时用不上"));
    } catch (e: any) { notify(td(String(e?.detail || "")) || t("操作没成功，请稍后再试")); }
    finally { setBusy(""); }
  };
  const drafts = () => [
    ...(pi.trim() ? [{ kind: "personal_instruction", text: pi.trim() }] : []),
    ...(hText.trim() ? [{ kind: "company_habit", text: `${t(HABIT_CATEGORY[hCat] || "")}：${hText.trim()}` }] : []),
    ...(rule.trim() ? [{ kind: "rule_text", text: rule.trim() }] : []),
    ...(kbText.trim() ? [{ kind: "kb_text", name: kbFile?.name || "", text: kbText }] : []),
  ];
  const ask = async () => {
    if (busy) return;
    if (!q.trim()) { notify(t("请先写一句要试问的话")); return; }
    const ds = drafts();
    if (!ds.length) { notify(t("请至少填一项草稿（个人指令 / 说话方式 / 资料 / 公司规定），才有「改完」可比")); return; }
    if (demo) { notify(t("演示模式下不会真的执行")); return; }
    if (!(await uiConfirm(t("会把这个问题问两遍（现在的样子、改完的样子），按积分扣两次。继续吗？")))) return;
    setBusy("ask"); setRes(null);
    try { setRes(await iso.trialAsk(q.trim(), ds, agent)); }
    catch (e: any) { notify(td(String(e?.detail || "")) || loadErrMsg(e) || t("操作没成功，请稍后再试")); }
    finally { setBusy(""); }
  };
  const apply = async (kind: string) => {
    if (busy || demo) return;
    setBusy(`apply-${kind}`);
    try {
      if (kind === "pi") await profileApi.save({ personal_instructions: pi.trim() });
      else if (kind === "habit") await api.colleagueHabitAdd(hAgent, hCat, hText.trim());
      else if (kind === "kb" && kbFile) await api.kbUpload([kbFile]);
      notify(t("已正式生效"));
    } catch (e: any) { notify(td(String(e?.detail || "")) || t("操作没成功，请稍后再试")); }
    finally { setBusy(""); }
  };
  const lab = { fontSize: 13, fontWeight: 600, margin: "10px 0 4px" } as const;
  return (<>
    <QsCard title={t("试验场")} sub={t("改之前先试问几句：同一个问题，「现在」和「改完」的回答并排看")}>
      {off && <div className="qs-note">{t("「试验场」开关关着（在「隔离与演练」页顶部的开关里）")}</div>}
      <div className="qs-note">{t("试问只放行查询，不会改任何数据、不会对外发送；每次试问会问两遍，按积分扣。同事的人设由服务方维护，这里改的是你们自己的指令、说话方式、资料和规定。")}</div>
      <div style={lab}>{t("问哪位同事")}</div>
      <select style={sel} value={agent} onChange={(e) => setAgent(e.target.value)} aria-label={t("问哪位同事")}>
        {Object.entries(AGENT_NAME).map(([k, v]) => <option key={k} value={k}>{t(v)}</option>)}
      </select>
      <div style={lab}>{t("个人指令草稿（只对你自己生效）")}</div>
      <textarea style={{ ...box, minHeight: 56 }} value={pi} onChange={(e) => setPi(e.target.value)} maxLength={1000} placeholder={t("比如：回答先给结论，金额用万元")} />
      <div style={lab}>{t("公司说话方式草稿")}</div>
      <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
        <select style={sel} value={hAgent} onChange={(e) => setHAgent(e.target.value)} aria-label={t("哪位同事")}>
          {Object.entries(HABIT_AGENTS).map(([k, v]) => <option key={k} value={k}>{t(v)}</option>)}
        </select>
        <select style={sel} value={hCat} onChange={(e) => setHCat(e.target.value)} aria-label={t("哪一类")}>
          {Object.entries(HABIT_CATEGORY).map(([k, v]) => <option key={k} value={k}>{t(v)}</option>)}
        </select>
        <input style={{ ...box, flex: "1 1 200px", width: "auto" }} value={hText} onChange={(e) => setHText(e.target.value)} maxLength={60} placeholder={t("一句话，比如：说话幽默一点")} />
      </div>
      <div style={lab}>{t("公司规定 / 口径草稿")}</div>
      <textarea style={{ ...box, minHeight: 56 }} value={rule} onChange={(e) => setRule(e.target.value)} maxLength={1000} placeholder={t("比如：客户问账期，一律说月结 30 天")} />
      <div style={lab}>{t("资料草稿（还没入库）")}</div>
      <input type="file" onChange={(e) => pickKb(e.target.files?.[0] || null)} aria-label={t("选一份资料")} />
      {busy === "kb" && <div className="qs-note">{t("正在读取…")}</div>}
      {!!kbScan.length && <ScanLine items={kbScan} style={{ marginTop: 6 }} />}
      {kbText && <div className="qs-note">{`${t("已读出")} ${kbText.length} ${t("个字，试问时当资料参考")}`}</div>}
      <div style={lab}>{t("要试问的话")}</div>
      <textarea style={{ ...box, minHeight: 56 }} value={q} onChange={(e) => setQ(e.target.value)} maxLength={2000} placeholder={t("比如：客户嫌贵怎么回？")} />
      <div style={{ paddingTop: 8 }}><QsBtn kind="pri" disabled={!!busy} onClick={ask}>{busy === "ask" ? t("试问中…") : t("试问")}</QsBtn></div>
    </QsCard>
    {res && <QsCard title={t("对比")} sub={t(AGENT_NAME[res.agent] || "")}>
      <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(260px, 1fr))", gap: 12 }}>
        {([["现在的样子", res.before], ["改完的样子", res.after]] as Array<[string, string]>).map(([k, v]) => (
          <div key={k} style={{ border: "1px solid #ebe9f1", borderRadius: 14, padding: 12, background: "#fff" }}>
            <div style={{ fontSize: 12.5, color: "#6b6878", marginBottom: 6 }}>{t(k)}</div>
            <div style={{ fontSize: 13.5, lineHeight: 1.7, whiteSpace: "pre-wrap", wordBreak: "break-word" }}>{v}</div>
          </div>
        ))}
      </div>
      <AiNote color="#8a8696" style={{ marginTop: 8 }} />
      <div style={{ display: "flex", gap: 8, flexWrap: "wrap", paddingTop: 10 }}>
        {pi.trim() && <QsBtn sm disabled={!!busy} onClick={() => apply("pi")}>{t("个人指令正式生效")}</QsBtn>}
        {hText.trim() && <QsBtn sm disabled={!!busy} onClick={() => apply("habit")}>{t("说话方式正式生效")}</QsBtn>}
        {kbFile && kbText && <QsBtn sm disabled={!!busy} onClick={() => apply("kb")}>{t("资料正式入库")}</QsBtn>}
      </div>
      {rule.trim() && <div className="qs-note">{t("公司规定请直接跟 AI 同事说一遍（会记进自动记忆的公司条目），或在「设置 › 自动记忆」里添加。")}</div>}
    </QsCard>}
  </>);
}
