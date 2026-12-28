// 连接中心：聊天渠道 / 内容发布平台 / CRM / 进销存·财务软件 / 邮件短信——一页看哪家连着、哪家要处理。只 2.0 外壳（「系统
// 状态」页最上面·只老板）。后端 /api/dashboard/connections/overview 逐个调各模块原有的状态接口、归一成同一形状。读不到
// 分三态：404 = 需要升级服务端 / 其它 = LoadFail（后端说明 + 重试）/ 某一组读不到 = 那一组单独写「暂时读不到」——绝不显
// 示成「没连」。
import { useCallback, useEffect, useState } from "react";
import { api } from "./api";
import { t, td, tf, useLang } from "./i18n";
import { LoadFail, loadErrMsg } from "./panelState";
import { QsCard, QsPill, QsRow, QsSkelRow } from "./SysUI";

type St = "connected" | "attention" | "not_connected" | "coming_soon" | "off";
const ST_CN: Record<St, string> = { connected: "已连接", attention: "需要处理", not_connected: "未连接", coming_soon: "即将开放", off: "已关" };
const ST_TONE: Record<St, "ok" | "bad" | "off" | "na"> = { connected: "ok", attention: "bad", not_connected: "off", coming_soon: "na", off: "off" };

function when(v: any): string {
  if (v == null || v === "") return "";
  const d = typeof v === "number" ? new Date(v > 1e12 ? v : v * 1000) : new Date(String(v));
  return Number.isNaN(d.getTime()) ? "" : d.toLocaleString();
}

export default function ConnectionCenter({ onNav, demo }: { onNav?: (page: string) => void; demo?: boolean }) {
  useLang();
  const [data, setData] = useState<any>(null);
  const [st, setSt] = useState<"loading" | "ok" | "old" | "err">("loading");
  const [err, setErr] = useState("");
  const [openGroup, setOpenGroup] = useState<string | null>(null);
  const load = useCallback(async () => {
    if (demo) { setData({ groups: [], total: {} }); setSt("ok"); return; }
    try {
      setData(await api.connectionsOverview()); setSt("ok");
    } catch (e: any) { setData(null); setSt(e?.status === 404 ? "old" : "err"); setErr(loadErrMsg(e)); }
  }, [demo]);
  useEffect(() => { void load(); }, [load]);

  if (st === "loading") return <QsCard title={t("连接中心")}>{[0, 1].map((i) => <QsSkelRow key={i} i={i} />)}</QsCard>;
  if (st === "old") return <QsCard title={t("连接中心")}><div className="qs-note">{t("需要先升级服务端，才能在这里一页看所有连接")}</div></QsCard>;
  if (st === "err") return <QsCard title={t("连接中心")}><LoadFail msg={err} onRetry={() => { setSt("loading"); void load(); }} /></QsCard>;
  const total = data?.total || {};
  const groups: any[] = data?.groups || [];
  return (
    <QsCard title={t("连接中心")} sub={t("各家连接一页看：哪家连着、哪家要处理")}
      action={<span style={{ display: "inline-flex", gap: 6 }}>
        {Number(total.attention || 0) > 0 && <QsPill tone="bad">{tf("{n} 个要处理", { n: String(total.attention) })}</QsPill>}
        <QsPill tone="ok">{tf("{n} 个已连接", { n: String(total.connected || 0) })}</QsPill>
      </span>}>
      {groups.map((g, gi) => {
        const items: any[] = g.items || [];
        const bad = items.filter((x) => x.state === "attention").length;
        const on = items.filter((x) => x.state === "connected").length;
        const open = openGroup === g.key || bad > 0;
        return (
          <div key={g.key}>
            <QsRow i={gi} first={gi === 0} go title={t(String(g.name))}
              tag={g.read_error ? <>{" "}<QsPill tone="bad">{t("读不到")}</QsPill></>
                : bad > 0 ? <>{" "}<QsPill tone="bad">{tf("{n} 个要处理", { n: String(bad) })}</QsPill></> : undefined}
              desc={g.read_error ? td(String(g.read_error)) : tf("已连接 {a} 个，共 {b} 个", { a: String(on), b: String(items.length) })}
              onClick={() => setOpenGroup(openGroup === g.key ? null : g.key)} />
            {open && !g.read_error && items.map((it, i) => (
              <div key={it.key} style={{ paddingLeft: 14 }}>
                <QsRow i={i} title={td(String(it.name))}
                  tag={<>{" "}<QsPill tone={ST_TONE[it.state as St] || "na"}>{t(ST_CN[it.state as St] || "—")}</QsPill></>}
                  desc={it.detail ? td(String(it.detail)) : (it.last_ok_at ? tf("最近正常：{x}", { x: when(it.last_ok_at) }) : undefined)}
                  go={!!(onNav && it.page && it.state !== "coming_soon")}
                  onClick={onNav && it.page && it.state !== "coming_soon" ? () => onNav(String(it.page)) : undefined} />
              </div>
            ))}
          </div>
        );
      })}
    </QsCard>
  );
}
