// 拍照识别：拍照认商品 + 现场照片检查（第 79 / 81 项接口早已就绪，这里补界面）。放在内容中心「素材库」右上角（两壳共享
// ContentCenter → MediaLibrary 同一处）：照片本来就是素材库里的东西，接口说明也写「放素材库 / 内容中心」。规矩：
// · 拍照认商品：结果只有候选产品（编号 / 品名 / 规格 / 为什么像）——**永远不显示价格**（后端认出的字也已抹掉价格写法；受管制品类另有合规提示）；
// · 现场照片检查：只显示规则包里四种确定性规则（要出现 / 不许出现 / 读数范围 / 至少几次）逐条的判定（通过 / 不通过 / 看不出）与依据，不让 AI 判对错；
// · 读接口三态：404＝需要升级服务端 / 其它＝LoadFail（后端说明 + 重试）/ 读到才显示——读不到绝不显示成「没有规则包」；
// · 演示模式不发请求（示例结果），不用原生弹框。
import { useCallback, useEffect, useRef, useState } from "react";
import AiNote from "./AiNote";
import { c10Api, type ProductCand, type SiteRule } from "./c10Api";
import { hasBackend } from "./api";
import { t, td, tf, useLang } from "./i18n";
import { LoadFail, loadErrMsg } from "./panelState";
import { QsBtn, QsPill } from "./SysUI";
import SegSlide from "./SegSlide";

type Pack = { name: string; rules: Array<{ id: string; kind: string; desc: string }> };
type Packs = { builtin: Record<string, Pack>; own: Record<string, Pack>; own_unavailable?: boolean };

const RESULT: Record<string, [string, "ok" | "bad" | "na"]> = { pass: ["通过", "ok"], fail: ["不通过", "bad"], unknown: ["看不出", "na"] };
const DEMO_PRODUCT = {
  ok: true, text_seen: "Lumen 维C泡腾片 20片 【价格不显示】",
  note: "按照片上认出的字和产品库比对；最可能的排第一，请核对。价格请用查价功能查。",
  candidates: [{ product_id: "P0012", product_name: "维C泡腾片", spec: "20片", category: "保健品", why: ["品名出现在照片里", "规格出现在照片里"] }],
};
const DEMO_PACKS: Packs = { builtin: { retail_display: { name: "门店陈列", rules: [] }, meter_reading: { name: "仪表读数", rules: [] } }, own: {} };
const DEMO_SITE = { ok: true, pack: "门店陈列", summary: { pass: 2, fail: 1, unknown: 1 },
  note: "按照片上认出的字逐条判断；「看不出」的请人工核对。",
  results: [{ id: "brand", desc: "货架上要看得到品牌标识", result: "pass", evidence: "认出「Lumen」" },
    { id: "price_tag", desc: "要有价签", result: "pass", evidence: "认出「价签」" },
    { id: "facings", desc: "排面至少 3 个", result: "fail", evidence: "认出 2 处" },
    { id: "no_expired", desc: "不能出现过期标识", result: "unknown", evidence: "照片上没认出字" }] as SiteRule[] };

const errOf = (e: any, fb: string): string => {
  const s = Number(e?.status || 0);
  if (s === 404 || s === 405) return t("这个功能需要把服务端升级到最新版本后使用");
  return td(loadErrMsg(e)) || t(fb);
};

function PhotoPick({ busy, onPick, label }: { busy: boolean; onPick: (f: File) => void; label: string }) {
  const ref = useRef<HTMLInputElement>(null);
  return (
    <>
      <input ref={ref} type="file" accept="image/*" capture="environment" style={{ display: "none" }}
        onChange={(e) => { const f = e.target.files?.[0]; if (ref.current) ref.current.value = ""; if (f) onPick(f); }} />
      <QsBtn kind="pri" sm disabled={busy} onClick={() => ref.current?.click()}>{busy ? t("识别中…") : t(label)}</QsBtn>
    </>
  );
}

function ProductTab({ demo }: { demo: boolean }) {
  const [busy, setBusy] = useState(false);
  const [res, setRes] = useState<any>(null);
  const [err, setErr] = useState("");
  const run = async (f: File) => {
    setErr(""); setRes(null);
    if (demo || !hasBackend()) { setRes(DEMO_PRODUCT); return; }
    setBusy(true);
    try { setRes(await c10Api.visualProduct(f)); }
    catch (e: any) { setErr(errOf(e, "这张照片没能识别，请稍后再试")); }
    finally { setBusy(false); }
  };
  const cands: ProductCand[] = res?.candidates || [];
  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
      <div className="qs-note">{t("拍包装正面（品名、批准文号或产品编号要清楚），系统按照片上认出的字和产品库比对。结果里不显示价格，要价格请用查价功能。")}</div>
      <div><PhotoPick busy={busy} onPick={run} label="拍照或选一张照片" /></div>
      {err && <div role="alert" style={{ fontSize: 13, color: "#b91c1c" }}>{err}</div>}
      {res && !res.ok && <div className="qs-note" style={{ color: "#b45309" }}>{td(res.note || "")}</div>}
      {res?.ok && (
        <>
          {res.is_prescription && <div role="note" style={{ fontSize: 13, color: "#b45309" }}>{td(res.compliance_note || "")}</div>}
          {!cands.length ? <div className="qs-note">{t("产品库里没找到对得上的产品，请核对照片或换个角度再拍")}</div>
            : cands.map((c, i) => (
              <div key={`${c.product_id}:${i}`} style={{ border: "1px solid var(--qs-line, #e4e1ec)", borderRadius: 14, padding: "10px 12px" }}>
                <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                  {i === 0 && <QsPill tone="acc">{t("最可能")}</QsPill>}
                  <b style={{ fontSize: 14 }}>{c.product_name || "—"}</b>
                  <span style={{ fontSize: 12.5, color: "#6b6878" }}>{[c.product_id, c.spec].filter(Boolean).join(" · ")}</span>
                </div>
                {(c.why || []).length > 0 && <div style={{ fontSize: 12.5, color: "#6b6878", marginTop: 4 }}>{c.why.map((w) => td(w)).join(t("；"))}</div>}
              </div>
            ))}
          {res.text_seen && <div style={{ fontSize: 12, color: "#8b8798" }}>{t("照片上认出的字：")}{res.text_seen}</div>}
          <div className="qs-note">{td(res.note || "")}</div>
          <AiNote color="#8a8597" style={{ textAlign: "left" }} />
        </>
      )}
    </div>
  );
}

function SiteTab({ demo }: { demo: boolean }) {
  const [packs, setPacks] = useState<Packs | null>(demo ? DEMO_PACKS : null);
  const [loadErr, setLoadErr] = useState<{ old?: boolean; msg?: string } | null>(null);
  const [pack, setPack] = useState("");
  const [busy, setBusy] = useState(false);
  const [res, setRes] = useState<any>(null);
  const [err, setErr] = useState("");
  const load = useCallback(() => {
    if (demo || !hasBackend()) { setPacks(DEMO_PACKS); setPack("retail_display"); return; }
    setLoadErr(null);
    c10Api.sitePacks().then((r: Packs) => {
      setPacks(r);
      const first = Object.keys(r.builtin || {})[0] || Object.keys(r.own || {})[0] || "";
      setPack((p) => p || first);
    }).catch((e: any) => {
      const s = Number(e?.status || 0);
      setLoadErr(s === 404 || s === 405 ? { old: true } : { msg: loadErrMsg(e) });
    });
  }, [demo]);
  useEffect(() => { load(); }, [load]);
  const run = async (f: File) => {
    setErr(""); setRes(null);
    if (demo || !hasBackend()) { setRes(DEMO_SITE); return; }
    if (!pack) return;
    setBusy(true);
    try { setRes(await c10Api.siteCheck(pack, f)); }
    catch (e: any) { setErr(errOf(e, "这张照片没能检查，请稍后再试")); }
    finally { setBusy(false); }
  };
  if (loadErr?.old) return <div className="qs-note" style={{ color: "#b45309" }}>{t("这个功能需要把服务端升级到最新版本后使用")}</div>;
  if (loadErr) return <LoadFail msg={loadErr.msg} onRetry={load} />;
  if (!packs) return <div className="qs-note">{t("正在载入…")}</div>;
  const opts: Array<[string, string]> = [
    ...Object.entries(packs.builtin || {}).map(([k, v]): [string, string] => [k, `${td(v.name)}${t("（示例）")}`]),
    ...Object.entries(packs.own || {}).map(([k, v]): [string, string] => [k, td(v.name)]),
  ];
  const sum = res?.summary || {};
  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
      <div className="qs-note">{t("选一个规则包，拍一张现场照片。系统只按照片上认出的字逐条做四种确定性判断：要出现、不许出现、读数范围、至少几次。")}</div>
      {packs.own_unavailable && <div className="qs-note" style={{ color: "#b45309" }}>{t("企业自己的规则包暂时读不到，下面只有出厂示例")}</div>}
      <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
        <select value={pack} onChange={(e) => { setPack(e.target.value); setRes(null); }} aria-label={t("规则包")}
          style={{ height: 32, borderRadius: 10, border: "1px solid #d9d5e3", padding: "0 10px", fontFamily: "inherit", maxWidth: "100%" }}>
          {opts.map(([k, lb]) => <option key={k} value={k}>{lb}</option>)}
        </select>
        <PhotoPick busy={busy || !pack} onPick={run} label="拍照检查" />
      </div>
      {err && <div role="alert" style={{ fontSize: 13, color: "#b91c1c" }}>{err}</div>}
      {res && !res.ok && <div className="qs-note" style={{ color: "#b45309" }}>{td(res.note || "")}</div>}
      {res?.ok && (
        <>
          <div style={{ fontSize: 13 }}>
            {tf("通过 {a} 条 · 不通过 {b} 条 · 看不出 {c} 条", { a: sum.pass ?? 0, b: sum.fail ?? 0, c: sum.unknown ?? 0 })}
          </div>
          {(res.results || []).map((r: SiteRule) => {
            const [lb, tone] = RESULT[r.result] || RESULT.unknown;
            return (
              <div key={r.id} style={{ display: "flex", alignItems: "flex-start", gap: 10, borderTop: "1px solid var(--qs-line, #eceaf2)", paddingTop: 8 }}>
                <QsPill tone={tone}>{t(lb)}</QsPill>
                <div style={{ minWidth: 0 }}>
                  <div style={{ fontSize: 13.5 }}>{td(r.desc) || r.id}</div>
                  {r.evidence && <div style={{ fontSize: 12.5, color: "#6b6878" }}>{td(r.evidence)}</div>}
                </div>
              </div>
            );
          })}
          <div className="qs-note">{td(res.note || "")}</div>
        </>
      )}
    </div>
  );
}

export default function PhotoCheck({ demo, accent }: { demo: boolean; accent?: string }) {
  useLang();
  const [tab, setTab] = useState<"product" | "site">("product");
  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
      <SegSlide size="sm" value={tab} options={[["product", t("拍照认商品")], ["site", t("现场照片检查")]]} onChange={setTab}
        label={t("拍照识别")} accent={accent} />
      {tab === "product" ? <ProductTab demo={demo} /> : <SiteTab demo={demo} />}
    </div>
  );
}
