// 系统页 ›「隔离区」（只老板·两个外壳共用组件·颜色走 qs 令牌）。每个隔离区（识别 / 渲染 / 计算 / 文件只读 / 媒体解码助
// 手 / 查毒）在不在跑、自己上报的资源用量。没上报就如实写「不上报」，不猜。读不到分三态：404 = 需要升级服务端 / 其它 =
// LoadFail / 读到才显示。
import { useCallback, useEffect, useState } from "react";
import { t, td, useLang } from "./i18n";
import { iso } from "./isolationApi";
import { LoadFail, loadErrMsg } from "./panelState";
import { QsCard, QsDot, QsRow, QsSkelRow } from "./SysUI";

const ST: Record<string, [string, "ok" | "bad" | "off" | "wait"]> = {
  running: ["在跑", "ok"], stopped: ["没在跑", "bad"], not_installed: ["没装", "off"], disabled: ["已关闭", "off"],
};

export default function ZonesCard({ demo }: { demo?: boolean }) {
  useLang();
  const [zs, setZs] = useState<any[]>([]);
  const [ls, setLs] = useState<"loading" | "ok" | "old" | "err">(demo ? "ok" : "loading");
  const [err, setErr] = useState("");
  const load = useCallback(async () => {
    if (demo) { setZs([]); setLs("ok"); return; }
    try { const r = await iso.zones(); setZs(r?.zones || []); setLs("ok"); }
    catch (e: any) { setLs(e?.status === 404 ? "old" : "err"); setErr(loadErrMsg(e)); }
  }, [demo]);
  useEffect(() => { load(); }, [load]);
  const use = (u: any) => !u ? t("这一区不上报资源用量")
    : [u.mem_mb != null ? `${t("内存")} ${u.mem_mb} MB` : "", u.cpu_s != null ? `${t("累计 CPU")} ${u.cpu_s} ${t("秒")}` : "",
      u.procs != null ? `${u.procs} ${t("个进程")}` : ""].filter(Boolean).join(" · ");
  return (
    <QsCard title={t("隔离区")} sub={t("外来内容和 AI 写的东西只在这些隔离的地方处理")}>
      {ls === "loading" ? [0, 1].map((i) => <QsSkelRow key={i} i={i} />)
        : ls === "old" ? <div className="qs-note">{t("需要升级服务端后才能查看隔离区状态")}</div>
        : ls === "err" ? <LoadFail msg={err} onRetry={() => { setLs("loading"); void load(); }} color="var(--qs-warn)" />
        // 真后端回空清单不是「演示模式」——分开说
        : !zs.length ? <div className="qs-note">{demo ? t("演示模式下不显示隔离区状态") : t("服务端这次没有返回任何隔离区的状态")}</div>
        : zs.map((z, i) => {
          const s = ST[z.state] || ST.stopped;
          return <QsRow key={z.key} i={i} first={i === 0} lead={<QsDot state={s[1]} />} title={t(z.name)}
            desc={`${td(z.desc)}${z.detail ? ` · ${td(z.detail)}` : ""}`} why={z.state === "running" ? use(z.usage) : undefined}
            right={<span style={{ color: s[1] === "ok" ? "var(--qs-ok)" : s[1] === "bad" ? "var(--qs-warn)" : "var(--qs-ink3)" }}>{t(s[0])}</span>} />;
        })}
    </QsCard>
  );
}
