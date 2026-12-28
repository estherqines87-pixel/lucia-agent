// 在线充值——「我的积分 → 充值」打开的浮层（两个外壳同一个组件，一行 openRecharge() 调用）。金额与积分以服务端档位表为准：
// 下单后按渠道给二维码 / 打开支付页 / 对公转账信息，然后每 3 秒查一次订单（回调丢了也由服务端主动查单补上），到账才说到
// 账。渠道没配齐的显示「即将开放」；整套没开 → 回到原来的「申请充值（服务方人工对接）」。读不到分三态（404＝需要升级服
// 务端）。
import { useCallback, useEffect, useState } from "react";
import { commerceApi, type PayOptions, type PayOrder, type PayRegion } from "./commerceApi";
import { t, td, tf, useLang } from "./i18n";
import { LoadFail, loadErrMsg } from "./panelState";
import { copyText } from "./copyText";
import { QsBtn, QsModal, QsPill, QsX, mountOverlay } from "./SysUI";
import { InvoiceList, openInvoiceRequest } from "./InvoiceRequest";   // 申请开票 / 开票记录

const ST_LABEL: Record<string, string> = { pending: "待支付", closed: "已关闭", paid: "已到账", part_refunded: "部分退款", refunded: "已退款" };
const ST_TONE: Record<string, "ok" | "off" | "acc" | "bad"> = { pending: "acc", closed: "off", paid: "ok", part_refunded: "bad", refunded: "off" };
const POLL_MS = 3000, POLL_MAX = 300;   // 最多查 15 分钟
// D5（C7）：服务端没给清单时用的国家 / 地区（与后端 market_region.REGIONS 同一套·名字是词典里的键）
const REGION_FALLBACK: PayRegion[] = [["CN", "中国"], ["MY", "马来西亚"], ["SG", "新加坡"], ["ID", "印度尼西亚"], ["TH", "泰国"], ["VN", "越南"],
  ["PH", "菲律宾"], ["JP", "日本"], ["KR", "韩国"], ["US", "美国"], ["GB", "英国"], ["AU", "澳大利亚"]].map(([code, name]) => ({ code, name, currency: "" }));

function openUrl(url: string) {
  if (!/^https:\/\//.test(url)) return;
  const d = (window as any).qkDesktop;
  if (d?.openExternal) { d.openExternal(url); return; }
  window.open(url, "_blank", "noopener,noreferrer");
}

// ① 查单轮询挪到浮层外——原来关掉浮层就停止查单，按钮却写「关闭（到账后自动更新）」，积分余额不会更新。
//    现在一张订单一个模块级查单器：浮层关了照查（最多 15 分钟），到账就调 onPaid 刷新余额，浮层已关时再提示一句。
// ② 网页里先开窗再填地址——原来下单 await 之后才 window.open，会被浏览器当成弹窗拦掉，却写「已在浏览器打开支付页面」。
type Watch = { no: string; st: PayOrder | null; stop: boolean; open: boolean; subs: Set<(o: PayOrder) => void> };
let _watch: Watch | null = null;
function watchOrder(no: string, onPaid?: () => void, toast?: (s: string) => void): Watch {
  if (_watch && _watch.no === no && !_watch.stop) return _watch;
  if (_watch) _watch.stop = true;
  const w: Watch = { no, st: null, stop: false, open: true, subs: new Set() };
  _watch = w;
  let polls = 0;
  const tick = async () => {
    if (w.stop) return;
    polls += 1;
    try {
      const o = await commerceApi.payOrder(no);
      w.st = o;
      w.subs.forEach((f) => { try { f(o); } catch { /* 订阅方出错不影响查单 */ } });
      if (o.status === "paid") {
        w.stop = true;
        onPaid?.();
        if (!w.open) toast?.(tf("已到账 {n} 积分", { n: Number(o.points || 0).toLocaleString() }));
        return;
      }
      if (o.status === "closed") { w.stop = true; return; }
    } catch { /* 网络抖动：下一轮再查 */ }
    if (polls < POLL_MAX && !w.stop) window.setTimeout(tick, POLL_MS);
  };
  window.setTimeout(tick, POLL_MS);
  return w;
}
function unwatch(no: string) { if (_watch && _watch.no === no) { _watch.stop = true; _watch = null; } }

export function openRecharge(opts: { onPaid?: () => void; onFallback?: () => void; toast?: (s: string) => void } = {}) {
  mountOverlay((close) => <RechargeDialog close={close} {...opts} />);
}

function RechargeDialog({ close, onPaid, onFallback, toast }: { close: () => void; onPaid?: () => void; onFallback?: () => void; toast?: (s: string) => void }) {
  useLang();
  const [data, setData] = useState<PayOptions | null>(null);
  const [pickRegion, setPickRegion] = useState(false);   // D5（C7）：老板点了「更改」→ 显示国家 / 地区选择
  const [regionBusy, setRegionBusy] = useState("");
  const [fail, setFail] = useState<string | null>(null);
  const [outdated, setOutdated] = useState(false);
  const [region, setRegion] = useState<"cn" | "intl">("cn");
  const [ch, setCh] = useState("");
  const [cur, setCur] = useState("");
  const [pkg, setPkg] = useState("");
  const [busy, setBusy] = useState(false);
  const [order, setOrder] = useState<any>(null);       // 下单回包（含 pay）
  const [status, setStatus] = useState<PayOrder | null>(null);
  const [err, setErr] = useState("");
  const [opened, setOpened] = useState(true);          // 支付页面真的打开了（网页里可能被浏览器拦下）

  const load = useCallback(async () => {
    try { setData(await commerceApi.payChannels()); setFail(null); }
    catch (e: any) { if (e?.status === 404) setOutdated(true); else setFail(loadErrMsg(e)); }
  }, []);
  useEffect(() => { void load(); }, [load]);

  const chans = (data?.channels || []);
  const avail = chans.filter((c) => c.available);
  const regions = (["cn", "intl"] as const).filter((r) => chans.some((c) => c.region === r));
  useEffect(() => {   // 默认选第一个能用的渠道所在地区
    if (avail.length && !avail.some((c) => c.region === region)) setRegion(avail[0].region);
  }, [data]);   // eslint-disable-line react-hooks/exhaustive-deps
  const chan = avail.find((c) => c.channel === ch && c.region === region) || avail.find((c) => c.region === region) || null;
  const pkgs = (data?.packages || []);
  const curs = chan ? chan.currencies.filter((c) => pkgs.some((p) => p.currency === c)) : [];
  const curNow = curs.includes(cur) ? cur : (curs[0] || "");
  const list = pkgs.filter((p) => p.currency === curNow);
  const pick = list.find((p) => p.package_id === pkg) || null;

  // 下单后查单（模块级查单器·浮层关了照查）：这里只订阅状态变化；浮层关掉时标记一下，到账时改用提示告诉老板
  useEffect(() => {
    if (!order?.order_no) return;
    const w = watchOrder(order.order_no, onPaid, toast);
    w.open = true;
    if (w.st) setStatus(w.st);
    const sub = (o: PayOrder) => setStatus(o);
    w.subs.add(sub);
    return () => { w.subs.delete(sub); w.open = false; };
  }, [order?.order_no]);   // eslint-disable-line react-hooks/exhaustive-deps

  const pay = async () => {
    if (!chan || !pick || busy) return;
    setBusy(true); setErr("");
    // 网页里要跳转付款的渠道：先在点击当下开一个空白窗口（不会被拦），下单回来再填地址；桌面端交给系统浏览器、不需要
    const desk = !!(window as any).qkDesktop?.openExternal;
    let win: Window | null = null;
    if (chan.kind === "redirect" && !desk) {
      try { win = window.open("", "_blank"); if (win) win.opener = null; } catch { win = null; }
    }
    try {
      const r = await commerceApi.payCreate(pick.package_id, chan.channel, curNow);
      setOrder(r);
      const url = String(r?.pay?.value || "");
      if (r?.pay?.kind === "redirect" && /^https:\/\//.test(url)) {
        if (desk) { openUrl(url); setOpened(true); }
        else if (win) { win.location.href = url; setOpened(true); }
        else setOpened(false);   // 浏览器把窗口拦了：如实说，给按钮让老板自己点开
      } else if (win) { try { win.close(); } catch { /* 忽略 */ } }
    } catch (e: any) {
      if (win) { try { win.close(); } catch { /* 忽略 */ } }
      setErr(e?.detail ? td(e.detail) : t("下单没成功，请稍后再试"));
    }
    finally { setBusy(false); }
  };

  // D5（C7）：按公司所在国家 / 地区用当地货币。还不知道在哪 → 先选；选了的地区还没开放 → 照实说，不拿别的币种顶上。
  const REGION_LIST: PayRegion[] = (data?.regions && data.regions.length ? data.regions : REGION_FALLBACK);
  const chooseRegion = async (code: string) => {
    if (regionBusy) return;
    setRegionBusy(code); setErr("");
    try { await commerceApi.paySetRegion(code); setPickRegion(false); setCh(""); setCur(""); setPkg(""); await load(); }
    catch (e: any) { if (e?.status !== 428) setErr(e?.detail ? td(e.detail) : t("没有保存成功，请稍后再试")); }
    finally { setRegionBusy(""); }
  };
  const regionPicker = (
    <div>
      <div style={{ padding: "4px 0 10px", color: "var(--qs-ink2)" }}>{t("请选择公司所在的国家 / 地区，在线充值会按当地货币收款：")}</div>
      <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
        {REGION_LIST.map((r) => <QsBtn key={r.code} sm disabled={!!regionBusy} kind={data?.region === r.code ? "pri" : undefined}
          onClick={() => void chooseRegion(r.code)}>{t(r.name || r.code)}{r.currency ? `（${r.currency}）` : ""}</QsBtn>)}
      </div>
      <div className="qs-note">{t("不在列表里的国家 / 地区暂时没有在线充值，请联系服务方。")}</div>
      {err && <div role="alert" style={{ color: "var(--qs-warn)", marginTop: 10 }}>{err}</div>}
      {data?.region && <div style={{ marginTop: 10 }}><QsBtn sm onClick={() => { setPickRegion(false); setErr(""); }}>{t("取消")}</QsBtn></div>}
    </div>
  );
  const regionLine = data?.region ? (
    <div className="qs-note" style={{ paddingTop: 0, display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap" }}>
      <span>{tf("按公司所在地「{x}」的当地货币（{c}）收款", { x: t(data.region_name || data.region), c: data.currency || "" })}</span>
      <QsBtn sm onClick={() => { setPickRegion(true); setErr(""); }}>{t("更改")}</QsBtn>
    </div>
  ) : null;

  const head = (
    <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", marginBottom: 12 }}>
      <div style={{ fontSize: 17, fontWeight: 650 }}>{t("在线充值")}</div>
      <QsX onClick={close} />
    </div>
  );
  const fallback = (
    <div style={{ display: "flex", gap: 8, flexWrap: "wrap", marginTop: 12 }}>
      {onFallback && <QsBtn onClick={() => { close(); onFallback(); }}>{t("联系服务方充值")}</QsBtn>}
      <span className="qs-note" style={{ padding: 0, alignSelf: "center" }}>{t("已有兑换码？关掉这里，在「我的积分」输入即可。")}</span>
    </div>
  );

  let body: any;
  if (outdated) body = <><div className="qs-note">{t("需要升级服务端后才能在线充值")}</div>{fallback}</>;
  else if (fail !== null) body = <><LoadFail msg={fail} onRetry={() => { setFail(null); void load(); }} color="var(--qs-warn)" />{fallback}</>;
  else if (!data) body = <div className="qs-note">{t("正在载入…")}</div>;
  else if (!order && (data.need_region || pickRegion)) body = <>{regionPicker}{fallback}</>;
  else if (!order && data.region && data.region_open === false) {
    body = (
      <div>
        {regionLine}
        <div role="status" style={{ padding: "8px 0 4px", fontSize: 15 }}>{t("该地区在线充值暂未开放，请联系服务方")}</div>
        {fallback}
      </div>
    );
  }
  else if (order) {
    const st = status?.status || "pending";
    const k = order.pay?.kind;
    body = (
      <div>
        <div style={{ display: "flex", alignItems: "baseline", gap: 10, flexWrap: "wrap" }}>
          <div style={{ fontSize: 22, fontWeight: 650 }}>{order.amount_text}</div>
          <div style={{ color: "var(--qs-ink2)" }}>{tf("到账 {n} 积分", { n: Number(order.points || 0).toLocaleString() })}</div>
          <QsPill tone={ST_TONE[st] || "off"}>{t(ST_LABEL[st] || st)}</QsPill>
        </div>
        <div className="qs-note" style={{ paddingTop: 4 }}>{t("订单号")} {order.order_no}</div>
        {st === "paid" ? (
          <div style={{ padding: "14px 0", fontSize: 15, color: "var(--qs-ok)" }}>
            {tf("已到账 {n} 积分，可以关闭这个窗口了。", { n: Number(order.points || 0).toLocaleString() })}
          </div>
        ) : st === "closed" ? (
          <div style={{ padding: "14px 0", color: "var(--qs-ink2)" }}>{t("这张订单已关闭（超时没付）。如果其实已经付了，会自动到账；也可以重新下单。")}</div>
        ) : k === "qr" && typeof order.pay?.qr_svg === "string" && order.pay.qr_svg.startsWith("data:image/svg+xml;base64,") ? (
          <div style={{ display: "flex", flexDirection: "column", alignItems: "center", gap: 8, padding: "10px 0" }}>
            <img src={order.pay.qr_svg} alt={t("付款二维码")} width={220} height={220} style={{ imageRendering: "pixelated", borderRadius: 8 }} />
            <div style={{ color: "var(--qs-ink2)" }}>{tf("请用{x}扫一扫付款", { x: t(chan?.label || "") })}</div>
          </div>
        ) : k === "redirect" ? (
          <div style={{ padding: "12px 0", lineHeight: 1.7, color: "var(--qs-ink2)" }}>
            {opened ? t("已在浏览器打开支付页面，付完回到这里，几秒内自动到账。") : t("支付页面没能自动打开（可能被浏览器拦下了），请点下面的按钮打开。付完回到这里，几秒内自动到账。")}
            <div style={{ marginTop: 8 }}><QsBtn sm kind={opened ? undefined : "pri"} onClick={() => { openUrl(String(order.pay?.value || "")); setOpened(true); }}>{opened ? t("重新打开支付页面") : t("打开支付页面")}</QsBtn></div>
          </div>
        ) : k === "bank" ? (
          <div style={{ padding: "12px 0", lineHeight: 1.7 }}>
            <div style={{ whiteSpace: "pre-wrap", background: "var(--qs-off-soft)", borderRadius: 10, padding: "10px 12px" }}>{String(order.pay?.value || "")}</div>
            <div style={{ marginTop: 8 }}>{tf("转账备注请填写订单号：{x}", { x: order.order_no })}
              <QsBtn sm onClick={() => { void copyText(order.order_no); toast?.(t("已复制")); }}>{t("复制订单号")}</QsBtn></div>
            <div className="qs-note">{t("服务方核对到账后确认，积分自动到账（一般一个工作日内）。")}</div>
          </div>
        ) : null}
        <div style={{ display: "flex", gap: 8, marginTop: 6 }}>
          {st !== "paid" && <QsBtn onClick={() => { unwatch(order.order_no); setOrder(null); setStatus(null); setOpened(true); }}>{t("换一种方式")}</QsBtn>}
          <QsBtn kind="pri" onClick={close}>{st === "paid" ? t("完成") : t("关闭（到账后自动更新）")}</QsBtn>
        </div>
      </div>
    );
  } else if (!avail.length) {
    body = (
      <div>
        <div style={{ padding: "4px 0 10px", color: "var(--qs-ink2)" }}>{t("在线充值即将开放。下面这些支付方式开通后就能直接付款：")}</div>
        {chans.map((c) => <div key={c.channel} style={{ display: "flex", justifyContent: "space-between", padding: "6px 0", borderTop: "1px solid var(--qs-line)" }}>
          <span>{t(c.label)}</span><QsPill tone="off">{t("即将开放")}</QsPill></div>)}
        {fallback}
      </div>
    );
  } else {
    body = (
      <div>
        {regionLine}
        {regions.length > 1 && (
          <div style={{ display: "flex", gap: 6, marginBottom: 10 }}>
            {regions.map((r) => <QsBtn key={r} kind={region === r ? "pri" : undefined} sm onClick={() => { setRegion(r); setCh(""); setPkg(""); }}>
              {r === "cn" ? t("国内支付") : t("海外支付")}</QsBtn>)}
          </div>
        )}
        <div className="qs-note" style={{ paddingTop: 0 }}>{t("支付方式")}</div>
        <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
          {chans.filter((c) => c.region === region).map((c) => (
            <button key={c.channel} type="button" disabled={!c.available} onClick={() => { setCh(c.channel); setPkg(""); }}
              style={{ cursor: c.available ? "pointer" : "default", padding: "8px 12px", borderRadius: 10, fontFamily: "inherit", fontSize: 13.5,
                border: `1px solid ${chan?.channel === c.channel ? "var(--qs-acc)" : "var(--qs-line2)"}`, opacity: c.available ? 1 : .55,
                background: chan?.channel === c.channel ? "var(--qs-acc-soft)" : "#fff", color: "var(--qs-ink)" }}>
              {t(c.label)}{!c.available && <span style={{ marginLeft: 6, color: "var(--qs-ink3)" }}>{t("即将开放")}</span>}
            </button>))}
        </div>
        {curs.length > 1 && (
          <div style={{ display: "flex", gap: 6, marginTop: 10 }}>
            {curs.map((c) => <QsBtn key={c} sm kind={curNow === c ? "pri" : undefined} onClick={() => { setCur(c); setPkg(""); }}>{c}</QsBtn>)}
          </div>
        )}
        <div className="qs-note">{t("充值档位")}</div>
        {!list.length ? <div className="qs-note" style={{ paddingTop: 0 }}>{t("这种支付方式暂时没有可选的档位")}</div> : (
          <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fill, minmax(150px, 1fr))", gap: 8 }}>
            {list.map((p) => (
              <button key={p.package_id} type="button" onClick={() => setPkg(p.package_id)}
                style={{ cursor: "pointer", textAlign: "left", padding: "12px 14px", borderRadius: 12, fontFamily: "inherit",
                  border: `1px solid ${pick?.package_id === p.package_id ? "var(--qs-acc)" : "var(--qs-line2)"}`,
                  background: pick?.package_id === p.package_id ? "var(--qs-acc-soft)" : "#fff", color: "var(--qs-ink)" }}>
                <div style={{ fontSize: 16, fontWeight: 650 }}>{p.amount_text}</div>
                <div style={{ fontSize: 12.5, color: "var(--qs-ink2)", marginTop: 2 }}>{tf("{n} 积分", { n: p.points.toLocaleString() })}</div>
              </button>))}
          </div>
        )}
        {err && <div role="alert" style={{ color: "var(--qs-warn)", marginTop: 10 }}>{err}</div>}
        <div style={{ display: "flex", gap: 8, marginTop: 14, alignItems: "center", flexWrap: "wrap" }}>
          <QsBtn kind="pri" disabled={!pick || busy} onClick={pay}>{busy ? t("正在下单…") : pick ? tf("去支付 {x}", { x: pick.amount_text }) : t("先选一个档位")}</QsBtn>
          <span className="qs-note" style={{ padding: 0 }}>{t("只按积分消耗，用多少扣多少。")}</span>
        </div>
      </div>
    );
  }
  return (
    <QsModal onClose={close} width={560} label={t("在线充值")}>
      {head}
      {body}
      {data && !order && <OrderHistory toast={toast} />}
    </QsModal>
  );
}

function OrderHistory({ toast }: { toast?: (s: string) => void }) {
  useLang();
  const [rows, setRows] = useState<PayOrder[] | null>(null);
  const [fail, setFail] = useState<string | null>(null);
  const load = useCallback(async () => {
    try { const r = await commerceApi.payOrders(); setRows(r.orders || []); setFail(null); }
    catch (e: any) { if (e?.status === 404) setRows([]); else setFail(loadErrMsg(e)); }
  }, []);
  useEffect(() => { void load(); }, [load]);
  if (fail !== null) return <LoadFail msg={fail} onRetry={() => { setFail(null); void load(); }} color="var(--qs-warn)" />;
  if (!rows || !rows.length) return null;
  return (
    <div style={{ marginTop: 16, borderTop: "1px solid var(--qs-line)", paddingTop: 10 }}>
      <div style={{ fontWeight: 600, marginBottom: 6 }}>{t("充值记录")}</div>
      {rows.slice(0, 10).map((o) => (
        <div key={o.order_no} style={{ display: "flex", alignItems: "center", gap: 10, padding: "6px 0", fontSize: 13.5, flexWrap: "wrap" }}>
          <span style={{ flex: "1 1 180px", minWidth: 0 }}>{o.amount_text} · {tf("{n} 积分", { n: Number(o.points).toLocaleString() })}
            <span style={{ color: "var(--qs-ink3)", marginLeft: 6 }}>{String(o.created_at || "").slice(0, 16).replace("T", " ")}</span></span>
          <QsPill tone={ST_TONE[o.status] || "off"}>{t(ST_LABEL[o.status] || o.status)}</QsPill>
          {(o.status === "paid" || o.status === "part_refunded") && <QsBtn sm onClick={() => openInvoiceRequest(o, toast)}>{t("申请开票")}</QsBtn>}
        </div>))}
      <InvoiceList toast={toast} />
    </div>
  );
}
