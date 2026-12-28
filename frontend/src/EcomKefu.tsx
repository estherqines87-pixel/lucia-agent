// 电商平台客服：「渠道与数据」页的「电商客服」页签（只 2.0 外壳·老板 + 经理）。淘宝 / 天猫、抖店、拼多多、Shopee、
// Lazada 的买家消息接口都要服务商资质（多数还要部署在平台指定的云上），办下来之前一律「即将开放」——这里逐家写清要什么资
// 质、平台对客服回复的硬规矩；绝不做商家后台的模拟点击。读接口失败分三态。
import { useCallback, useEffect, useState } from "react";
import { b6Api } from "./api";
import { t, td, useLang } from "./i18n";
import { LoadFail, loadErrMsg } from "./panelState";
import { QsCard, QsPill, QsRow, QsSkelRow } from "./SysUI";

export default function EcomKefu({ demo }: { demo?: boolean; isBoss?: boolean; notify: (m: string) => void }) {
  useLang();
  const [items, setItems] = useState<any[] | null>(demo ? [] : null);
  const [err, setErr] = useState<any>(null);
  const load = useCallback(() => {
    if (demo) return;
    setErr(null);
    b6Api.ecomKefuPlatforms().then((r: any) => setItems(Array.isArray(r?.platforms) ? r.platforms : [])).catch((e: any) => setErr(e || {}));
  }, [demo]);
  useEffect(load, [load]);
  return (
    <QsCard title={t("电商客服")} sub={t("AI 客服接平台买家消息")}>
      <div style={{ fontSize: 12.5, color: "#8d8a99", marginBottom: 8 }}>
        {t("这几家平台的买家消息接口都要服务商资质，资质办下来之前暂时接不了；接上之后 AI 客服的回复会自动去掉站外联系方式和链接（平台明令禁止）。")}
      </div>
      {err ? (err.status === 404 ? <div style={{ color: "#c2410c", fontSize: 13.5 }}>{t("需要先升级服务端，才能在这里查看电商客服")}</div>
        : <LoadFail msg={loadErrMsg(err)} onRetry={load} />)
        : items === null ? <QsSkelRow i={0} />
          // 真后端回空清单不是「演示模式」——分开说
          : items.length === 0 ? <div style={{ fontSize: 13.5, color: "#8d8a99" }}>{demo ? t("演示模式不显示平台规则") : t("服务端这次没有返回任何电商平台")}</div>
            : items.map((p, i) => (
              <QsRow key={p.key} i={i} first={i === 0}
                title={<>{t(p.name)}<span style={{ marginLeft: 8 }}><QsPill tone={p.available ? "ok" : "off"}>{p.available ? t("已接通") : t("即将开放")}</QsPill></span></>}
                desc={<>{t("接口")}：{td(p.api)}<br />{t("资质")}：{td(p.qualify)}<br />{t("平台规矩")}：{td(p.rules)}</>} />
            ))}
    </QsCard>
  );
}
