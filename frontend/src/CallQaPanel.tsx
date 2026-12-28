// 「助手与自动化 › 通话质检」（接口早已就绪，这里补界面与录音上传入口）。后端 poc_pharma/recognition_api.py（
// shared/call_qa）。整个功能由 FF_CALL_QA 控制（**出厂关**·启用前请自行确认当地合规要求）：没开只显示说明，不给上传入口。每一通都要勾
// 「客户已同意录音」，没勾按钮点不了（后端也硬拦 400）。结果页只显示计数与规则命中（谁、第几秒、哪条规则、高 / 中风险）
// 与漏说的必说项——不显示原话；原始转写不保存，录音做完当场删。读接口三态：404＝需要升级服务端 / 其它＝LoadFail / 读到才
// 显示。只老板 / 经理（BizHub 里 roles 守 + 接口 _biz_viewer）。
import { useCallback, useEffect, useRef, useState } from "react";
import { c10Api, type CallQaFinding } from "./c10Api";
import { t, td, tf, useLang } from "./i18n";
import { LoadFail, loadErrMsg } from "./panelState";
import { QsBtn, QsCard, QsPill } from "./SysUI";
import SegSlide from "./SegSlide";
import type { PanelProps } from "./BizHub";

type Info = { enabled: boolean; checklist: string[]; max_mb: number };
type Res = { findings: CallQaFinding[]; missing: string[]; counts: { high?: number; medium?: number; missing?: number };
  segments?: number; speakers?: number };

const DEMO_INFO: Info = { enabled: true, checklist: ["有效期", "退换货", "发票"], max_mb: 200 };
const DEMO_RES: Res = { segments: 42, speakers: 2, counts: { high: 1, medium: 1, missing: 1 }, missing: ["发票"],
  findings: [{ speaker: "说话人1", start: 95, kind: "违规承诺", severity: "high" },
    { speaker: "说话人1", start: 212, kind: "口头报价 / 让价", severity: "medium" }] };

const mmss = (s: number | null | undefined): string => {
  if (s == null || !Number.isFinite(Number(s))) return "—";
  const n = Math.max(0, Math.floor(Number(s)));
  return `${Math.floor(n / 60)}:${String(n % 60).padStart(2, "0")}`;
};

function Result({ r }: { r: Res }) {
  const c = r.counts || {};
  return (
    <QsCard flat title={t("质检结果")} sub={t("只有计数与规则命中，不显示原话；原始转写没有保存")}>
      <div style={{ fontSize: 13.5, marginBottom: 8 }}>
        {tf("高风险 {a} 处 · 中风险 {b} 处 · 漏说 {c} 项", { a: c.high ?? 0, b: c.medium ?? 0, c: c.missing ?? 0 })}
        {r.segments != null && <span style={{ color: "#6b6878" }}>{" · "}{tf("共 {n} 段 · {m} 个说话人", { n: r.segments, m: r.speakers ?? 0 })}</span>}
      </div>
      {!r.findings.length ? <div className="qs-note">{t("没有命中任何规则")}</div> : r.findings.map((f, i) => (
        <div key={i} style={{ display: "flex", alignItems: "center", gap: 10, padding: "6px 0", borderTop: "1px solid var(--qs-line, #eceaf2)", flexWrap: "wrap" }}>
          <QsPill tone={f.severity === "high" ? "bad" : "acc"}>{f.severity === "high" ? t("高风险") : t("中风险")}</QsPill>
          <span style={{ fontSize: 13.5 }}>{td(f.kind)}</span>
          <span style={{ fontSize: 12.5, color: "#6b6878" }}>{td(f.speaker)} · {mmss(f.start)}</span>
        </div>
      ))}
      {r.missing.length > 0 && (
        <div style={{ marginTop: 10, fontSize: 13 }}>{t("整通没说到：")}{r.missing.map((m) => td(m)).join(t("、"))}</div>
      )}
    </QsCard>
  );
}

export default function CallQaPanel({ demo, notify }: PanelProps) {
  useLang();
  const [info, setInfo] = useState<Info | null>(demo ? DEMO_INFO : null);
  const [ls, setLs] = useState<"loading" | "ok" | "old" | "err">(demo ? "ok" : "loading");
  const [err, setErr] = useState("");
  const [mode, setMode] = useState<"audio" | "text">("audio");
  const [consent, setConsent] = useState(false);
  const [list, setList] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [res, setRes] = useState<Res | null>(null);
  const [runErr, setRunErr] = useState("");
  const fileIn = useRef<HTMLInputElement>(null);

  const load = useCallback(async () => {
    if (demo) { setInfo(DEMO_INFO); setList(DEMO_INFO.checklist.join("、")); setLs("ok"); return; }
    try {
      const r: Info = await c10Api.callQaInfo();
      setInfo(r); setList((r.checklist || []).join("、")); setLs("ok");
    } catch (e: any) { setInfo(null); setLs(Number(e?.status) === 404 ? "old" : "err"); setErr(loadErrMsg(e)); }
  }, [demo]);
  useEffect(() => { void load(); }, [load]);

  const run = async () => {
    if (!consent || busy) return;
    setRunErr(""); setRes(null);
    if (demo) { setRes(DEMO_RES); notify(t("演示模式 · 示例结果")); return; }
    setBusy(true);
    try {
      const r = mode === "audio"
        ? (file ? await c10Api.callQaUpload(file, consent, list) : null)
        : await c10Api.callQaText(text, consent, list.split(/[、,，;；\n]+/).map((x) => x.trim()).filter(Boolean));
      if (r) { setRes(r as Res); setFile(null); setText(""); setConsent(false); }
    } catch (e: any) {
      const s = Number(e?.status || 0);
      setRunErr(s === 404 || s === 405 ? t("这个功能需要把服务端升级到最新版本后使用") : (td(loadErrMsg(e)) || t("这一通没能质检，请稍后再试")));
    } finally { setBusy(false); }
  };

  if (ls === "loading") return <div className="qs-note">{t("正在载入…")}</div>;
  if (ls === "old") return <div className="qs-note" style={{ color: "#b45309" }}>{t("这个功能需要把服务端升级到最新版本后使用")}</div>;
  if (ls === "err" || !info) return <LoadFail msg={err} onRetry={load} />;
  if (!info.enabled) {
    return (
      <QsCard flat title={t("销售通话质检")}>
        <div className="qs-note">{t("这项功能没有打开。它涉及通话录音合规（要客户同意、各地法律要求不同），请老板先确认合规做法，再在右上角打开。")}</div>
      </QsCard>
    );
  }
  const canRun = consent && !busy && (mode === "audio" ? !!file : text.trim().length > 0);
  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 14 }}>
      <QsCard flat title={t("销售通话质检")} sub={t("全程本机、按固定规则查：违规承诺、返点回扣、口头让价赠送、受管制品报价、绝对化用语，以及必说项有没有漏")}>
        <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
          <SegSlide size="sm" value={mode} options={[["audio", t("上传录音")], ["text", t("贴文字")]]} onChange={(k) => { setMode(k); setRes(null); }} label={t("质检方式")} />
          {mode === "audio" ? (
            <div style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
              <input ref={fileIn} type="file" accept="audio/*,video/mp4,video/quicktime,.amr,.m4a,.opus" style={{ display: "none" }}
                onChange={(e) => { setFile(e.target.files?.[0] || null); if (fileIn.current) fileIn.current.value = ""; }} />
              <QsBtn sm onClick={() => fileIn.current?.click()}>{file ? t("换一段录音") : t("选择录音")}</QsBtn>
              <span style={{ fontSize: 12.5, color: "#6b6878", minWidth: 0, overflow: "hidden", textOverflow: "ellipsis" }}>
                {file ? file.name : tf("支持常见录音格式，最大 {n}MB", { n: info.max_mb })}</span>
            </div>
          ) : (
            <textarea value={text} onChange={(e) => setText(e.target.value.slice(0, 20000))} rows={6} aria-label={t("通话文字")}
              placeholder={t("每行一句，可以带「销售：」「客户：」前缀")}
              style={{ width: "100%", boxSizing: "border-box", borderRadius: 12, border: "1px solid #d9d5e3", padding: 10, fontFamily: "inherit", fontSize: 13.5 }} />
          )}
          <label style={{ display: "flex", flexDirection: "column", gap: 4, fontSize: 13 }}>
            <span>{t("必说清单（用顿号或逗号隔开）")}</span>
            <input value={list} onChange={(e) => setList(e.target.value.slice(0, 300))} aria-label={t("必说清单")}
              style={{ height: 32, borderRadius: 10, border: "1px solid #d9d5e3", padding: "0 10px", fontFamily: "inherit" }} />
          </label>
          <label style={{ display: "flex", alignItems: "flex-start", gap: 8, fontSize: 13.5, cursor: "pointer" }}>
            <input type="checkbox" checked={consent} onChange={(e) => setConsent(e.target.checked)} style={{ marginTop: 3 }} />
            <span>{t("我确认这通电话的客户已同意录音（每一通都要确认）")}</span>
          </label>
          <div style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
            <QsBtn kind="pri" sm disabled={!canRun} onClick={run}>{busy ? t("质检中…") : t("开始质检")}</QsBtn>
            {!consent && <span style={{ fontSize: 12.5, color: "#b45309" }}>{t("没勾「客户已同意录音」不能质检")}</span>}
          </div>
          {runErr && <div role="alert" style={{ fontSize: 13, color: "#b91c1c" }}>{runErr}</div>}
          <div className="qs-note">{t("录音做完质检当场删除，转写不保存；结果只留计数与规则命中。")}</div>
        </div>
      </QsCard>
      {res && <Result r={res} />}
    </div>
  );
}
