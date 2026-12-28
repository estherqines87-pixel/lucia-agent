// 电商订单：「渠道与数据」页的「电商订单」页签（只 2.0 外壳·老板 + 经理）。平台规则逐家写清（要什么资质、能不能自动同步、
// 怎么导出）；没资质的平台用导出文件导入（预览 → 确认·同一订单号覆盖更新不重复）。订单里有受管制品类商品时金额不显示（
// 后端判·前端只照着显示「不显示」）。读接口失败分三态。不用原生 prompt / confirm / alert。老板可按条删除整条订单（买家
// 昵称 / 手机号的个人信息删除请求·uiConfirm）。
import { useCallback, useEffect, useRef, useState } from "react";
import { b6Api } from "./api";
import { uiConfirm } from "./confirm";
import { t, td, useLang } from "./i18n";
import { LoadFail, loadErrMsg } from "./panelState";
import { QsBtn, QsCard, QsPill, QsRow, QsSkelRow } from "./SysUI";

const STATUS: Record<string, string> = { pending_payment: "待付款", paid: "已付款", shipped: "已发货", completed: "已完成",
  closed: "已关闭", refunding: "退款中", refunded: "已退款", unknown: "状态未知" };
const DEMO_P = [{ key: "taobao", name: "淘宝 / 天猫", auto: false, rule: "订单接口要入驻淘宝开放平台成为服务商，订单数据只能在聚石塔（阿里云指定环境）里处理；办下来之前用导出文件导入。",
  export: "千牛卖家中心 → 交易 → 已卖出的宝贝 → 批量导出（订单报表）", configured: false }];
const DEMO_O = [{ id: 1, platform_name: "淘宝 / 天猫", order_no: "001234567890", status: "shipped", amount: "128.00", items: [{ name: "维C泡腾片", qty: 2 }], paid_at: Date.now() / 1000 - 3600 }];

function when(ts?: number): string { if (!ts) return ""; try { return new Date(ts * 1000).toLocaleString(); } catch { return ""; } }

export default function EcomOrders({ demo, isBoss, notify }: { demo?: boolean; isBoss?: boolean; notify: (m: string) => void }) {
  useLang();
  const [plat, setPlat] = useState<any>(demo ? { platforms: DEMO_P, sync: {} } : null);
  const [err, setErr] = useState<any>(null);
  const [orders, setOrders] = useState<any[] | null>(demo ? DEMO_O : null);
  const [oerr, setOerr] = useState<any>(null);
  const [pick, setPick] = useState("taobao");
  const [prev, setPrev] = useState<any>(null);
  const [busy, setBusy] = useState(false);
  const fileRef = useRef<HTMLInputElement>(null);
  const load = useCallback(() => {
    if (demo) return;
    setErr(null); setOerr(null);
    b6Api.ecomPlatforms().then(setPlat).catch((e: any) => setErr(e || {}));
    b6Api.ecomOrders().then((r: any) => setOrders(Array.isArray(r?.items) ? r.items : [])).catch((e: any) => setOerr(e || {}));
  }, [demo]);
  useEffect(load, [load]);
  const upload = async (f: File | undefined) => {
    if (!f) return;
    if (demo) { notify(t("演示模式不会真的导入")); return; }
    setBusy(true); setPrev(null);
    try { setPrev(await b6Api.ecomPreview(pick, f)); }
    catch (e: any) { notify(loadErrMsg(e) ? td(loadErrMsg(e)) : t("没有成功，请稍后再试")); }
    finally { setBusy(false); if (fileRef.current) fileRef.current.value = ""; }
  };
  const commit = async () => {
    setBusy(true);
    try { const r = await b6Api.ecomCommit(prev.token); notify(`${t("已导入")}：${t("新增")} ${r.new} · ${t("更新")} ${r.updated}`); setPrev(null); load(); }
    catch (e: any) { notify(loadErrMsg(e) ? td(loadErrMsg(e)) : t("没有成功，请稍后再试")); }
    finally { setBusy(false); }
  };
  const remove = async (id: number) => {
    if (!(await uiConfirm(t("删除这条订单？订单和买家昵称、手机号会一起删掉，删了找不回来。")))) return;
    if (demo) { notify(t("演示模式不会真的修改")); return; }
    setBusy(true);
    try { const r = await b6Api.ecomDelete(id); notify(r?.deleted ? t("已删除") : t("这一条已经不在了")); load(); }
    catch (e: any) { notify(loadErrMsg(e) ? td(loadErrMsg(e)) : t("没有成功，请稍后再试")); }
    finally { setBusy(false); }
  };
  const syncNow = async () => {
    setBusy(true);
    try { const r = await b6Api.ecomSync(); notify(`${td(r.note || "")} ${r.count}`); load(); }
    catch (e: any) { notify(loadErrMsg(e) ? td(loadErrMsg(e)) : t("没有成功，请稍后再试")); }
    finally { setBusy(false); }
  };
  if (err) return <QsCard title={t("电商订单")}>{err.status === 404
    ? <div style={{ color: "#c2410c", fontSize: 13.5 }}>{t("需要先升级服务端，才能在这里使用电商订单")}</div>
    : <LoadFail msg={loadErrMsg(err)} onRetry={load} />}</QsCard>;
  if (!plat) return <QsCard title={t("电商订单")}><QsSkelRow i={0} /></QsCard>;
  const anyAuto = (plat.platforms || []).some((p: any) => p.configured);
  return (<>
    <QsCard title={t("导入订单")} sub={t("没有接口资质的平台，用后台导出的订单文件导入")}>
      <div style={{ display: "flex", gap: 6, flexWrap: "wrap", marginBottom: 10 }}>
        {(plat.platforms || []).map((p: any) => (
          <QsBtn key={p.key} sm kind={p.key === pick ? "pri" : undefined} onClick={() => { setPick(p.key); setPrev(null); }}>{t(p.name)}</QsBtn>
        ))}
      </div>
      {(() => { const p = (plat.platforms || []).find((x: any) => x.key === pick); return p ? (
        <div style={{ fontSize: 13, color: "#55535f", lineHeight: 1.7, marginBottom: 10 }}>
          <div>{t("接入方式")}：{td(p.rule)}</div>
          <div>{t("怎么导出")}：{td(p.export)}</div>
          {p.auto && <div>{p.configured ? <QsPill tone="ok">{t("已自动同步")}</QsPill> : <QsPill tone="off">{t("还没配好自动同步")}</QsPill>}</div>}
        </div>) : null; })()}
      <input ref={fileRef} type="file" accept=".csv,.xlsx,.xlsm,.txt" style={{ display: "none" }} onChange={(e) => void upload(e.target.files?.[0])} />
      <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
        <QsBtn kind="pri" disabled={busy} onClick={() => fileRef.current?.click()}>{busy ? t("正在读取…") : t("选择导出文件")}</QsBtn>
        {isBoss && anyAuto && <QsBtn disabled={busy} onClick={() => void syncNow()}>{t("立即同步")}</QsBtn>}
      </div>
      {prev && (
        <div style={{ marginTop: 12, border: "1px solid #ebe9f1", borderRadius: 14, padding: "12px 14px", fontSize: 13.5 }}>
          <div style={{ fontWeight: 600 }}>{t("认出")} {prev.orders} {t("单")}</div>
          {prev.info?.bad_amount ? <div style={{ color: "#c2410c" }}>{t("有金额认不出的行")}：{prev.info.bad_amount}</div> : null}
          {prev.info?.skipped ? <div style={{ color: "#8d8a99" }}>{t("跳过的说明行 / 统计行")}：{prev.info.skipped}</div> : null}
          {(prev.sample || []).map((o: any) => (
            <div key={o.order_no} style={{ color: "#55535f" }}>{o.order_no} · {t(STATUS[o.status] || o.status)} · {o.amount_hidden ? t("金额不显示") : (o.amount ?? "—")}</div>
          ))}
          <div style={{ display: "flex", gap: 8, marginTop: 10 }}>
            <QsBtn kind="pri" disabled={busy} onClick={() => void commit()}>{t("确认导入")}</QsBtn>
            <QsBtn disabled={busy} onClick={() => setPrev(null)}>{t("取消")}</QsBtn>
          </div>
        </div>
      )}
    </QsCard>
    <QsCard title={t("电商订单")}>
      {oerr ? <LoadFail msg={loadErrMsg(oerr)} onRetry={load} />
        : orders === null ? <QsSkelRow i={0} />
          : orders.length === 0 ? <div style={{ fontSize: 13.5, color: "#8d8a99" }}>{t("还没有导入或同步过电商订单")}</div>
            : orders.map((o, i) => (
              <QsRow key={o.id ?? o.order_no} i={i} first={i === 0}
                title={<>{o.order_no}<span style={{ marginLeft: 8 }}><QsPill tone="off">{t(o.platform_name || "")}</QsPill></span></>}
                desc={`${t(STATUS[o.status] || o.status)} · ${(o.items || []).map((x: any) => `${x.name}×${x.qty}`).join("、")} · ${when(o.paid_at || o.created_at)}`}
                right={<div style={{ display: "flex", gap: 8, alignItems: "center", justifyContent: "flex-end", flexWrap: "wrap" }}>
                  {o.amount_hidden ? <span style={{ color: "#8d8a99", fontSize: 12.5 }}>{t("金额不显示")}</span> : <span>{o.amount ? `${o.amount}` : "—"}</span>}
                  {isBoss && o.id != null && <QsBtn sm kind="danger" disabled={busy} onClick={() => void remove(Number(o.id))}>{t("删除")}</QsBtn>}
                </div>} />
            ))}
    </QsCard>
  </>);
}
