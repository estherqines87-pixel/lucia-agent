// 帮助中心：常见问题 + 操作视频，客户自己查。放在「帮助与工单」页的第一个页签。文章 = 软件自带的常见问题（中 / 英 / 马，
// 连不上服务方也能看）+ 服务方在服务方后台发布的文章（同一主题用服务方那篇）。正文是纯文本按段落显示（不渲染 HTML）；视
// 频只开 https 链接（桌面端用系统浏览器打开）。「有帮助 / 没帮助」只计数不记是谁。
import { useCallback, useEffect, useState } from "react";
import { getLang, t, td, tDemo, useLang } from "./i18n";
import { commerceApi } from "./commerceApi";
import { LoadFail, loadErrMsg } from "./panelState";
import { QsBtn, QsCard, QsPill, QsRow } from "./SysUI";

const CAT_ORDER = ["", "start", "points", "ai", "help", "video"];
const CAT_LABEL: Record<string, string> = { "": "全部", points: "积分与付费", start: "开始使用", ai: "AI 同事", help: "帮助与支持", video: "操作视频" };

function openVideo(url: string) {
  if (!/^https:\/\//.test(url)) return;
  const d = (window as any).qkDesktop;
  if (d?.openExternal) { d.openExternal(url); return; }
  window.open(url, "_blank", "noopener,noreferrer");
}

export default function HelpCenter({ demo, onAsk }: { demo?: boolean; onAsk?: () => void }) {
  useLang();
  const lang = getLang();
  const [q, setQ] = useState("");
  const [cat, setCat] = useState("");
  const [data, setData] = useState<any>(null);
  const [fail, setFail] = useState<string | null>(null);
  const [outdated, setOutdated] = useState(false);
  const [off, setOff] = useState("");
  const [open, setOpen] = useState<string | null>(null);

  const load = useCallback(async () => {
    if (demo) { setData(tDemo({ articles: [{ id: "b:points-basics", title: "积分是怎么扣的？", category: "points", snippet: "Lucia 只按积分消耗计费。" }], source: "builtin" })); return; }   // E5-3：演示数据跟界面语言（只查词典·真实数据不经过）
    try { setData(await commerceApi.helpList(lang, q)); setFail(null); }
    catch (e: any) { if (e?.status === 404) setOutdated(true); else if (e?.status === 403) setOff(String(e?.detail || "")); else setFail(loadErrMsg(e)); }
  }, [demo, lang, q]);
  useEffect(() => { const tm = setTimeout(() => { void load(); }, q ? 300 : 0); return () => clearTimeout(tm); }, [load, q]);

  if (outdated) return <QsCard><div className="qs-note">{t("需要升级服务端后才能使用帮助中心")}</div></QsCard>;
  if (off) return <QsCard><div className="qs-note">{td(off)}</div></QsCard>;
  const rows: any[] = (data?.articles || []).filter((a: any) => !cat || a.category === cat || (cat === "video" && a.has_video));
  return (
    <QsCard title={t("常见问题")} sub={data?.source === "builtin" ? t("暂时连不上服务方，先显示软件自带的常见问题") : ""}>
      <input value={q} onChange={(e) => setQ(e.target.value)} placeholder={t("搜一搜，比如：充值、发票、知识库")} aria-label={t("搜索帮助")}
        style={{ width: "100%", boxSizing: "border-box", padding: "9px 12px", borderRadius: 10, border: "1px solid var(--qs-line2)",
          background: "#fff", color: "var(--qs-ink)", fontSize: 13.5, fontFamily: "inherit", outline: "none", marginBottom: 10 }} />
      <div style={{ display: "flex", gap: 6, flexWrap: "wrap", marginBottom: 6 }}>
        {CAT_ORDER.map((k) => <QsBtn key={k || "all"} sm kind={cat === k ? "pri" : undefined} onClick={() => setCat(k)}>{t(CAT_LABEL[k])}</QsBtn>)}
      </div>
      {fail !== null ? <LoadFail msg={fail} onRetry={() => { setFail(null); void load(); }} color="var(--qs-warn)" />
        : !data ? <div className="qs-note">{t("正在载入…")}</div>
        : !rows.length ? <div className="qs-note" style={{ padding: "12px 0" }}>{t("没找到相关的内容。")}</div>
        : rows.map((a, i) => (
          <QsRow key={a.id} i={i} first={i === 0} onClick={() => setOpen(open === a.id ? null : a.id)}
            title={String(a.title || "")} desc={open === a.id ? "" : String(a.snippet || "")}
            right={a.has_video ? <QsPill tone="acc">{t("有视频")}</QsPill> : null}>
            {open === a.id && <Article id={a.id} demo={demo} lang={lang} />}
          </QsRow>))}
      <div style={{ display: "flex", alignItems: "center", gap: 10, marginTop: 12, flexWrap: "wrap" }}>
        <span className="qs-note" style={{ padding: 0 }}>{t("没找到答案？")}</span>
        {onAsk && <QsBtn sm onClick={onAsk}>{t("提交工单")}</QsBtn>}
      </div>
    </QsCard>
  );
}

function Article({ id, lang, demo }: { id: string; lang: string; demo?: boolean }) {
  useLang();
  const [a, setA] = useState<any>(null);
  const [fail, setFail] = useState<string | null>(null);
  const [voted, setVoted] = useState(false);
  const load = useCallback(async () => {
    if (demo) { setA(tDemo({ id, body: "Lucia 只按积分消耗计费：AI 同事每办一件事按实际用量扣积分，用多少扣多少，没有月费。" })); return; }
    try { setA(await commerceApi.helpGet(id, lang)); setFail(null); } catch (e: any) { setFail(loadErrMsg(e)); }
  }, [demo, id, lang]);
  useEffect(() => { void load(); }, [load]);
  if (fail !== null) return <LoadFail msg={fail} onRetry={() => { setFail(null); void load(); }} color="var(--qs-warn)" />;
  if (!a) return <div className="qs-note">{t("正在载入…")}</div>;
  const vote = async (useful: boolean) => { setVoted(true); if (!demo) { try { await commerceApi.helpVote(id, useful); } catch { /* 计数失败不打扰用户 */ } } };
  return (
    <div onClick={(e) => e.stopPropagation()} style={{ padding: "6px 0 4px" }}>
      {String(a.body || "").split("\n").filter(Boolean).map((p: string, i: number) => (
        <p key={i} style={{ margin: "4px 0 8px", fontSize: 13.5, lineHeight: 1.75, color: "var(--qs-ink)" }}>{p}</p>))}
      {a.video_url && /^https:\/\//.test(a.video_url) && <QsBtn sm onClick={() => openVideo(a.video_url)}>{t("看操作视频")}</QsBtn>}
      <div style={{ display: "flex", alignItems: "center", gap: 8, marginTop: 8 }}>
        {voted ? <span className="qs-note" style={{ padding: 0 }}>{t("谢谢反馈")}</span> : (<>
          <span className="qs-note" style={{ padding: 0 }}>{t("这篇有帮助吗？")}</span>
          <QsBtn sm onClick={() => vote(true)}>{t("有帮助")}</QsBtn>
          <QsBtn sm onClick={() => vote(false)}>{t("没帮助")}</QsBtn></>)}
      </div>
    </div>
  );
}
