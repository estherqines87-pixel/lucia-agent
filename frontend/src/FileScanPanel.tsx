// 隔离与演练 ›「查毒记录」。上半：查毒现在是什么状态（开没开 / 引擎在不在 / 病毒库哪天更新的 / 近 30 天查了几个、拦了几
// 个）——没配引擎如实写「未启用查毒」，绝不说安全。下半：每份外来文件的查毒记录（知识库 / 简历 / 对话中枢 / 飞书 / 企业
// 微信 / 海外渠道），老板看全公司，其他人只看自己的。只读：不发任何写请求；读不到分三态（404 需要升级 / 其它 LoadFail /
// 读到才显示）。
import { useCallback, useEffect, useState } from "react";
import { t, td, tDemo, useLang } from "./i18n";
import { iso } from "./isolationApi";
import { groupByDay, hm, QsDay, toDate } from "./listKit";
import { LoadFail, loadErrMsg } from "./panelState";
import { ScanPill } from "./ScanBadge";
import { QsCard, QsDot, QsRow, QsSkelRow, QsStat } from "./SysUI";

type Rec = { id: number; at: number | null; source_label: string; name: string; size: number; state: string; label: string;
  blocked: boolean; safe: boolean; signature: string; findings: Array<{ label: string; level: string }> };

const ENGINE_TEXT: Record<string, [string, "ok" | "bad" | "off" | "wait"]> = {
  ok: ["查毒已开启", "ok"], stale: ["病毒库需要更新", "wait"], unavailable: ["查毒服务暂时不可用", "bad"],
  not_configured: ["未启用查毒", "off"], disabled: ["查毒已关闭", "off"],
};
const DEMO_STATUS = { enabled: true, state: "not_configured", engine: { configured: false }, max_mb: 100, last30: { total: 3, clean: 0, blocked: 1, skipped: 2 } };
const DEMO_RECS: Rec[] = [
  { id: 3, at: Math.floor(Date.now() / 1000) - 600, source_label: "简历", name: "张…简历.pdf", size: 182000, state: "suspicious", label: "有风险·已拦下",
    blocked: true, safe: false, signature: "", findings: [{ label: "文件伪装成文档，实际是可执行程序，已拦下", level: "block" }] },
  { id: 2, at: Math.floor(Date.now() / 1000) - 3600, source_label: "知识库", name: "产品手册.docx", size: 820000, state: "skipped", label: "未启用查毒",
    blocked: false, safe: false, signature: "", findings: [] },
];

const kb = (n: number) => (n >= 1048576 ? `${(n / 1048576).toFixed(1)} MB` : `${Math.max(1, Math.round(n / 1024))} KB`);

export default function FileScanPanel({ demo }: { demo?: boolean }) {
  useLang();
  const [st, setSt] = useState<any>(null);
  const [recs, setRecs] = useState<Rec[]>([]);
  const [ls, setLs] = useState<"loading" | "ok" | "old" | "err">(demo ? "ok" : "loading");
  const [err, setErr] = useState("");

  const load = useCallback(async () => {
    if (demo) { setSt(DEMO_STATUS); setRecs(tDemo(DEMO_RECS)); setLs("ok"); return; }   // E5-3：演示数据跟界面语言（只查词典·真实数据不经过）
    try {
      const [s, r] = await Promise.all([iso.scanStatus(), iso.scanRecords("all", 100)]);
      setSt(s); setRecs((r?.items || []) as Rec[]); setLs("ok");
    } catch (e: any) { setLs(e?.status === 404 ? "old" : "err"); setErr(loadErrMsg(e)); }
  }, [demo]);
  useEffect(() => { load(); }, [load]);

  const eng = st?.engine || {};
  const et = ENGINE_TEXT[String(st?.state || "")] || ["未启用查毒", "off"];
  const l30 = st?.last30 || {};
  const dbDate = eng.db_time ? new Date(Number(eng.db_time) * 1000).toISOString().slice(0, 10) : "";
  return (<>
    <QsCard title={t("外来文件查毒")} sub={t("知识库、简历、对话中枢、飞书、企业微信收到的文件，识别之前先查一遍")}>
      {ls === "loading" ? <QsSkelRow i={0} />
        : ls === "old" ? <div className="qs-note">{t("需要升级服务端后才能查看查毒状态")}</div>
        : ls === "err" ? <LoadFail msg={err} onRetry={() => { setLs("loading"); void load(); }} color="var(--qs-warn)" />
        : (<>
          <QsRow first lead={<QsDot state={et[1]} />} title={t(et[0])}
            desc={st?.state === "not_configured" ? t("还没装查毒引擎：文件照常识别，但不会显示「已查毒·安全」。可执行程序伪装成文档、压缩包里藏程序这类明显的风险照样会拦下。")
              : st?.state === "disabled" ? t("运维把查毒总闸关了：文件不再查毒，界面如实显示「查毒已关闭」。")
              : st?.state === "unavailable" ? t("查毒服务连不上：这段时间收到的文件会标「查毒没完成·未确认安全」。")
              : `${t("病毒库更新于")} ${dbDate || "—"}${eng.db_age_days != null ? ` · ${eng.db_age_days} ${t("天前")}` : ""}`}
            right={st?.state === "ok" ? <ScanPill scan={{ state: "clean", safe: true }} /> : undefined} />
          <div style={{ display: "grid", gridTemplateColumns: "repeat(3, minmax(0, 1fr))", gap: 10, padding: "10px 0 4px" }}>
            <QsStat value={Number(l30.total || 0)} label={t("近 30 天查过的文件")} />
            <QsStat value={Number(l30.clean || 0)} label={t("已查毒·安全")} tone="ok" />
            <QsStat value={Number(l30.blocked || 0)} label={t("拦下的文件")} tone={Number(l30.blocked || 0) ? "bad" : ""} />
          </div>
          <div className="qs-note">{`${t("单份超过")} ${st?.max_mb || 100} MB ${t("的文件不查毒，会标「文件太大·未查毒」。")}`}</div>
        </>)}
    </QsCard>
    <QsCard title={t("查毒记录")} sub={t("每份外来文件一条；文件名加密保存，删除账户后改成打码名")}>
      {ls === "loading" ? [0, 1].map((i) => <QsSkelRow key={i} i={i} />)
        : ls !== "ok" ? <div className="qs-note">{t("查毒状态读到后才能列出记录。")}</div>
        : !recs.length ? <div className="qs-note">{t("还没有收到过外来文件。")}</div>
        : groupByDay(recs, (r) => r.at).map((g) => (
          <section key={g.key}>
            <QsDay label={g.label} n={g.rows.length} />
            {g.rows.map((r, i) => (
              <QsRow key={r.id} i={i} first={i === 0} lead={<QsDot state={r.blocked ? "bad" : r.safe ? "ok" : r.state === "error" ? "wait" : "off"} />}
                title={r.name || t("（文件名已加密，暂时读不出）")}
                desc={[hm(toDate(r.at)), t(r.source_label), kb(r.size), r.signature].filter(Boolean).join(" · ")}
                why={r.findings.length ? r.findings.map((f) => td(f.label)).join("；") : undefined}
                right={<ScanPill scan={{ state: r.state, safe: r.safe, blocked: r.blocked }} />} />
            ))}
          </section>
        ))}
    </QsCard>
  </>);
}
