// 隔离与演练 ›「流程试跑」：先用假单子把一个业务流程从头跑一遍——每一步会怎么推进、会做什么，一行真数据都不写。自动判定
// 步用的是流程引擎真的判定（只是换成假数据）；人工步可选「当作已确认」接着往下看，或停在那一步。
import { useCallback, useEffect, useState } from "react";
import { t, td, useLang } from "./i18n";
import { iso } from "./isolationApi";
import { LoadFail, loadErrMsg } from "./panelState";
import { QsBtn, QsCard, QsDot, QsPill, QsRow, QsSkelRow } from "./SysUI";

const FACTS: Array<[string, string]> = [["customer_profile", "假单子里客户画像已建"], ["customer_agreement", "假单子里协议已录"], ["first_order", "假单子里首单已落"]];
const ST: Record<string, [string, "ok" | "wait" | "off"]> = {
  auto_ok: ["自动推进", "ok"], manual_ok: ["人工确认", "ok"], auto_wait: ["停在这里", "wait"], manual_wait: ["等人工确认", "wait"],
};
const sel = { height: 32, borderRadius: 8, border: "1px solid #d9d5e3", background: "#fff", padding: "0 8px", fontFamily: "inherit", fontSize: 13 } as const;

export default function FlowTrialPanel({ demo, notify }: { demo?: boolean; notify: (m: string) => void }) {
  useLang();
  const [tpls, setTpls] = useState<any[]>([]);
  const [tpl, setTpl] = useState("");
  const [facts, setFacts] = useState<Record<string, boolean>>({ customer_profile: true, customer_agreement: true, first_order: true });
  const [confirm, setConfirm] = useState(true);
  const [res, setRes] = useState<any>(null);
  const [busy, setBusy] = useState(false);
  const [ls, setLs] = useState<"loading" | "ok" | "old" | "err">(demo ? "ok" : "loading");
  const [err, setErr] = useState("");
  const load = useCallback(async () => {
    if (demo) { setTpls([{ key: "new_customer", name: "新客户开发", steps: 5 }]); setTpl("new_customer"); setLs("ok"); return; }
    try { const r = await iso.flowTemplates(); setTpls(r?.templates || []); setTpl((r?.templates || [])[0]?.key || ""); setLs("ok"); }
    catch (e: any) { setLs(e?.status === 404 ? "old" : "err"); setErr(loadErrMsg(e)); }
  }, [demo]);
  useEffect(() => { load(); }, [load]);
  const run = async () => {
    if (busy || !tpl) return;
    if (demo) { notify(t("演示模式下不会真的执行")); return; }
    setBusy(true);
    try { setRes(await iso.flowTrialRun(tpl, facts, confirm)); }
    catch (e: any) { notify(td(String(e?.detail || "")) || t("操作没成功，请稍后再试")); }
    finally { setBusy(false); }
  };
  return (<>
    <QsCard title={t("流程试跑")} sub={t("用假单子把业务流程从头跑一遍，看每一步会怎么推进；一行真数据都不写")}>
      {ls === "loading" ? <QsSkelRow i={0} />
        : ls === "old" ? <div className="qs-note">{t("需要升级服务端后才能使用这个功能")}</div>
        : ls === "err" ? <LoadFail msg={err} onRetry={() => { setLs("loading"); void load(); }} color="var(--qs-warn)" />
        : (<>
          <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center", padding: "4px 0" }}>
            <select style={sel} value={tpl} onChange={(e) => setTpl(e.target.value)} aria-label={t("流程")}>
              {tpls.map((x) => <option key={x.key} value={x.key}>{`${td(x.name)}（${x.steps} ${t("步")}）`}</option>)}
            </select>
            <QsBtn kind="pri" disabled={busy || !tpl} onClick={run}>{busy ? t("试跑中…") : t("开始试跑")}</QsBtn>
          </div>
          <div style={{ display: "flex", gap: 14, flexWrap: "wrap", fontSize: 13, padding: "6px 0" }}>
            {FACTS.map(([k, label]) => (
              <label key={k} style={{ display: "flex", gap: 5, alignItems: "center" }}>
                <input type="checkbox" checked={!!facts[k]} onChange={(e) => setFacts({ ...facts, [k]: e.target.checked })} />{t(label)}
              </label>
            ))}
            <label style={{ display: "flex", gap: 5, alignItems: "center" }}>
              <input type="checkbox" checked={confirm} onChange={(e) => setConfirm(e.target.checked)} />{t("人工步当作已确认、接着往下看")}
            </label>
          </div>
        </>)}
    </QsCard>
    {res && <QsCard title={td(res.name)} sub={res.done ? t("假单子走完了全部步骤") : `${t("停在第")} ${res.stopped_at} ${t("步")}`}>
      {(res.steps || []).map((s: any, i: number) => {
        const st = ST[s.status] || ["", "off"];
        return <QsRow key={s.index} i={i} first={i === 0} lead={<QsDot state={st[1]} />}
          title={<>{`${s.index}. ${td(s.name)}`}<span style={{ marginLeft: 8 }}><QsPill tone={st[1] === "ok" ? "ok" : "acc"}>{t(st[0])}</QsPill></span></>}
          desc={td(s.evidence)} why={(s.will_do || []).length ? `${t("会做的事")}：${(s.will_do || []).map((w: string) => td(w)).join("；")}` : undefined} />;
      })}
      <div className="qs-note">{t("试跑只记录会做的事，一件都没做、一行真数据都没写。")}</div>
    </QsCard>}
  </>);
}
