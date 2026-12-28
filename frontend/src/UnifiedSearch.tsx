// 全局搜索——一句话搜资料、图片、录音、视频片段、素材库、以前的对话。后端 GET search/everything：全程本机检索、按这个人
// 能看到的范围过滤（素材库员工只看自己的、以前的对话只搜本人的、机密资料只老板），片段已过受管制品价格清洗。音视频命中
// 带秒数（第 86 / 87 项时间索引·素材库讲话时间点）：显示成「第 3 分 12 秒」，素材库有预览的点一下从那一秒开始播。读不到
// 分三态：404＝需要升级服务端 / 其它＝LoadFail（后端说明 + 重试）/ 某一路读不到＝如实说。
import { useEffect, useRef, useState } from "react";
import { api, contentFileBlob } from "./api";
import { t, td, useLang } from "./i18n";
import { LoadFail, loadErrMsg } from "./panelState";
import { QsCard, QsRow, QsSkelRow } from "./SysUI";

const GROUP_TITLE: Record<string, string> = { doc: "资料", image: "图片", audio: "录音", video: "视频片段", media: "素材库", chat: "以前的对话" };
const PARTIAL_NAME: Record<string, string> = { kb: "公司资料", kb_confidential: "机密资料", kb_time: "音视频时间索引", media: "素材库", chat: "以前的对话" };

export function fmtAt(sec: any): string {
  const n = Number(sec);
  if (!Number.isFinite(n) || n < 0) return "";
  const m = Math.floor(n / 60), s = Math.floor(n % 60);
  return m ? `${t("第")} ${m} ${t("分")} ${s} ${t("秒")}` : `${t("第")} ${s} ${t("秒")}`;
}

const DEMO = {
  q: "报价", total: 3, partial: [],
  groups: [
    { key: "doc", title: "资料", items: [{ title: "2026 价目说明.pdf", snippet: "…报价单有效期 30 天，含税…", source: "kb" }] },
    { key: "video", title: "视频片段", items: [{ title: "产品培训.mp4", snippet: "报价流程第三步", t: 192, hit_kind: "screen", source: "kb_time" }] },
    { key: "chat", title: "以前的对话", items: [{ title: "上周给华东客户的报价", snippet: "按协议价出了一版…", date: "11-08", source: "chat" }] },
  ],
};

/** 预览地址是后端相对路径、要带会话头——原来 <video src={相对路径}> 在网页跨站 / 桌面 file:// 下放不出。照素材库（
 *  MediaSift）的做法：先带鉴权取成 blob 再放，载入后跳到命中的那一秒；关掉 / 换一条就释放。 */
function SeekPreview({ url, at }: { url: string; at: number }) {
  useLang();
  const ref = useRef<HTMLVideoElement>(null);
  const [src, setSrc] = useState("");
  const [st, setSt] = useState<"loading" | "ok" | "err">("loading");
  const [err, setErr] = useState("");
  const [gen, setGen] = useState(0);
  useEffect(() => {
    let alive = true, made = "";
    setSt("loading");
    contentFileBlob(url).then((b) => {
      made = URL.createObjectURL(b);
      if (!alive) { URL.revokeObjectURL(made); return; }
      setSrc(made); setSt("ok");
    }).catch((e: any) => { if (alive) { setErr(loadErrMsg(e)); setSt("err"); } });
    return () => { alive = false; if (made) URL.revokeObjectURL(made); };
  }, [url, gen]);
  if (st === "loading") return <QsSkelRow i={0} />;
  if (st === "err") return <LoadFail msg={err || t("预览暂时放不出来")} onRetry={() => setGen((g) => g + 1)} color="var(--qs-warn)" />;
  return <video ref={ref} src={src} controls autoPlay playsInline style={{ width: "100%", borderRadius: 12 }}
    onLoadedMetadata={() => { const el = ref.current; if (el) { try { el.currentTime = Math.max(0, Math.floor(at)); } catch { /* 跳不过去：从头放 */ } } }} />;
}

export default function UnifiedSearch({ demo, narrow }: { demo?: boolean; narrow?: boolean }) {
  useLang();
  const [q, setQ] = useState("");
  const [data, setData] = useState<any>(null);
  const [busy, setBusy] = useState(false);
  const [fail, setFail] = useState<string | null>(null);
  const [outdated, setOutdated] = useState(false);
  const [play, setPlay] = useState<{ url: string; t: number } | null>(null);

  const run = async () => {
    const qq = q.trim();
    if (!qq || busy) return;
    if (demo) { setData(DEMO); return; }
    setBusy(true); setFail(null); setData(null);
    try { setData(await api.searchEverything(qq)); }
    catch (e: any) { if (e?.status === 404) setOutdated(true); else setFail(loadErrMsg(e)); }
    finally { setBusy(false); }
  };

  const groups: any[] = data?.groups || [];
  const partial: string[] = data?.partial || [];

  return (
    <div className={`qs qs-page${narrow ? " qs-one" : ""}`}>
      <section className="qs-hero qs-in" aria-label={t("全局搜索")}>
        <div className="qs-hero-main">
          <div style={{ minWidth: 0 }}>
            <div className="qs-hero-tt">{t("全局搜索")}</div>
            <div className="qs-hero-sub">{t("一句话搜资料、图片、录音、视频片段、素材库和你以前的对话——只在这台服务器上查，只给你看得到的内容。")}</div>
          </div>
        </div>
      </section>
      <QsCard>
        <form onSubmit={(e) => { e.preventDefault(); void run(); }} style={{ display: "flex", gap: 8 }}>
          <input value={q} onChange={(e) => setQ(e.target.value)} maxLength={80} placeholder={t("想找什么？比如：华东客户的报价、培训视频里讲退货的那段")}
            aria-label={t("搜索内容")}
            style={{ flex: 1, minWidth: 0, fontSize: 14, padding: "10px 12px", borderRadius: 12, border: "1px solid var(--qs-line)", background: "var(--qs-well, #f4f4f6)", color: "var(--qs-ink)" }} />
          <button type="submit" className="qk-pri" disabled={busy || !q.trim()}>{busy ? t("搜索中…") : t("搜索")}</button>
        </form>
      </QsCard>
      {outdated ? <QsCard><div className="qs-note">{t("需要升级服务端后才能使用全局搜索")}</div></QsCard>
        : fail !== null ? <QsCard><LoadFail msg={fail} onRetry={() => void run()} color="var(--qs-warn)" /></QsCard>
          : busy ? <QsCard>{[0, 1, 2].map((i) => <QsSkelRow key={i} i={i} />)}</QsCard>
            : data == null ? null : (
              <>
                {partial.length > 0 && (
                  <QsCard><div className="qs-note">{t("部分来源暂时读不到，下面的结果可能不全：")}{partial.map((k) => t(PARTIAL_NAME[k] || k)).join("、")}</div></QsCard>
                )}
                {!groups.length && !partial.length && (
                  <QsCard><div className="qs-note" style={{ padding: "14px 0" }}>{t("没搜到相关内容，换个说法或少写几个字再试试。")}</div></QsCard>
                )}
                {groups.map((g) => (
                  <QsCard key={g.key} title={t(GROUP_TITLE[g.key] || g.title)} sub={`${(g.items || []).length}`}>
                    {(g.items || []).map((it: any, i: number) => {
                      const at = fmtAt(it.t);
                      const where = it.hit_kind === "screen" ? t("画面文字") : it.hit_kind === "speech" ? t("讲话") : it.hit_kind === "tag" || it.hit_kind === "desc" ? t("画面") : "";
                      const playUrl = it?.ref?.play_url;
                      return (
                        <QsRow key={`${g.key}-${i}`} i={i} first={i === 0}
                          onClick={playUrl ? () => setPlay({ url: String(playUrl), t: Number(it.t) || 0 }) : undefined}
                          title={td(String(it.title || ""))}
                          desc={[at, where, it.date ? String(it.date) : "", it.confidential ? t("机密") : ""].filter(Boolean).join(" · ")}
                          why={String(it.snippet || "")} />
                      );
                    })}
                  </QsCard>
                ))}
              </>
            )}
      {play && (
        <QsCard title={t("预览")} action={<button type="button" className="qk-obtn" onClick={() => setPlay(null)}>{t("关闭")}</button>}>
          <SeekPreview key={`${play.url}|${play.t}`} url={play.url} at={play.t} />
        </QsCard>
      )}
    </div>
  );
}
