// 全渠道客户身份：「渠道与数据」页的「客户身份」页签（只 2.0 外壳·老板 + 经理）。同一位客户在 WhatsApp / 邮件 / 短信 /
// 网页客服 / 企业微信等渠道的身份，系统按联系方式指纹去认是哪位客户：把握高的自动连、把握一般的列在这里等人点认、把握低
// 的不连。这里只显示渠道、打码的称呼和候选客户——不出任何号码或邮箱。读接口失败分三态；业务视图没开时照实说（不显示成「
// 没有待确认」）。不用原生 prompt / confirm / alert（不是这位客户走 uiConfirm）。
import { useCallback, useEffect, useState } from "react";
import { omniApi } from "./api";
import { uiConfirm } from "./confirm";
import { t, td, useLang } from "./i18n";
import { LoadFail, loadErrMsg } from "./panelState";
import { QsBtn, QsCard, QsPill, QsRow, QsSkelRow } from "./SysUI";

const DEMO = [{ id: 1, channel: "whatsapp", channel_name: "WhatsApp", label: "A•••d", has_phone: true, has_email: false, confidence: 0.72,
  candidates: [{ entity_id: 11, label: "Maple Retail", confidence: 0.72 }, { entity_id: 12, label: "Riverside Store", confidence: 0.66 }] }];

function pct(v: unknown): string { const n = Number(v); return Number.isFinite(n) ? `${Math.round(n * 100)}%` : "—"; }

export default function OmniIdentityPanel({ demo, notify }: { demo?: boolean; isBoss?: boolean; notify: (m: string) => void }) {
  useLang();
  const [data, setData] = useState<{ enabled: boolean; items: any[] } | null>(demo ? { enabled: true, items: DEMO } : null);
  const [err, setErr] = useState<any>(null);
  const [busy, setBusy] = useState(0);
  const load = useCallback(() => {
    if (demo) return;
    setErr(null);
    omniApi.pending().then((r: any) => setData({ enabled: r?.enabled !== false, items: Array.isArray(r?.items) ? r.items : [] }))
      .catch((e: any) => setErr(e || {}));
  }, [demo]);
  useEffect(load, [load]);
  const decide = async (id: number, approve: boolean, entityId: number | null) => {
    if (!approve && !(await uiConfirm(t("确定这不是列出的任何一位客户吗？以后同样的线索不会再把这位客户提给你。")))) return;
    if (demo) { notify(t("演示模式不会真的修改")); return; }
    setBusy(id);
    try {
      await omniApi.decide(id, approve, entityId);
      notify(approve ? t("已连上这位客户") : t("已标记为不是"));
      load();
    } catch (e: any) { notify(loadErrMsg(e) ? td(loadErrMsg(e)) : t("没有成功，请稍后再试")); }
    finally { setBusy(0); }
  };
  const head = <div style={{ fontSize: 12.5, color: "#8d8a99", marginBottom: 10 }}>
    {t("同一位客户在各个渠道的身份，系统按联系方式去认：把握高的自动连上，把握一般的列在这里请你确认，把握低的不连。这里不显示任何号码或邮箱。")}
  </div>;
  if (err) return <QsCard title={t("客户身份")}>{err.status === 404
    ? <div style={{ color: "#c2410c", fontSize: 13.5 }}>{t("需要先升级服务端，才能在这里确认客户身份")}</div>
    : <LoadFail msg={loadErrMsg(err)} onRetry={load} />}</QsCard>;
  return (
    <QsCard title={t("客户身份")} sub={t("跨渠道认出同一位客户")}>
      {head}
      {data === null ? <QsSkelRow i={0} />
        : !data.enabled ? <div style={{ fontSize: 13.5, color: "#8d8a99" }}>{t("业务视图还没开，客户身份暂时不会自动合并。")}</div>
          : data.items.length === 0 ? <div style={{ fontSize: 13.5, color: "#8d8a99" }}>{t("目前没有需要你确认的客户身份。")}</div>
            : data.items.map((it, i) => (
              <QsRow key={it.id} i={i} first={i === 0}
                title={<>{td(it.channel_name || it.channel)}{it.label ? `·${it.label}` : ""}
                  <span style={{ marginLeft: 8 }}><QsPill tone="acc">{t("把握")} {pct(it.confidence)}</QsPill></span></>}
                desc={<>{it.has_phone ? t("有电话线索") : it.has_email ? t("有邮箱线索") : t("只有称呼线索")}</>}>
                <div style={{ display: "flex", gap: 6, flexWrap: "wrap", marginTop: 8 }}>
                  {(it.candidates || []).map((c: any) => (
                    <QsBtn key={c.entity_id} sm kind="pri" disabled={busy === it.id} onClick={() => void decide(it.id, true, Number(c.entity_id))}>
                      {t("是")} {c.label ? td(String(c.label)) : `#${c.entity_id}`}（{pct(c.confidence)}）
                    </QsBtn>
                  ))}
                  <QsBtn sm disabled={busy === it.id} onClick={() => void decide(it.id, false, null)}>{t("都不是")}</QsBtn>
                </div>
              </QsRow>
            ))}
    </QsCard>
  );
}
