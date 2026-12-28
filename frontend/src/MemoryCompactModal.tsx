// 整理记忆弹窗（点「整理记忆」要看到加载过程 + 整理了哪些）三段：加载（读取旧对话 → 归纳要点 → 存档·接口没回之前停在第
// 二步转圈，绝不假装秒完）→ 结果（整理了 N 段对话·时间范围·花名/标题/日期·归纳出的要点）/ 空（note）/ 错（error·再试一
// 次）。调用参数与归纳逻辑不动：run 由调用方传入（LiquidApp / ModuleDetail 都是 api.memoryCompact()）。减法标准：白底不
// 透明·圆角 16·轻阴影·遮罩不模糊；只有一个实心主按钮（完成），其余文字链接。
import { useEffect, useRef, useState, type CSSProperties } from "react";
import { t, td, useLang } from "./i18n";

const INK = "#18171d", INK2 = "#55535f", INK3 = "#8d8a99", LINE = "#ebe9f1";
const ACC = "#6d28d9", OK = "#15803d", WARN = "#c2410c";
const STEPS = ["读取旧对话", "归纳要点", "存档"];
const BAR = [18, 60, 100];   // 进度条按步骤推进；接口返回即走满

type Phase = "loading" | "done" | "empty" | "error";

const day = (iso: any): string => (iso ? String(iso).slice(0, 10) : "");

export const overlayStyle: CSSProperties = {
  position: "fixed", inset: 0, zIndex: 70, display: "flex", alignItems: "center", justifyContent: "center",
  padding: 16, background: "rgba(20,16,40,.28)",
};
export const boxStyle: CSSProperties = {
  background: "#fff", borderRadius: 16, border: `1px solid ${LINE}`, boxShadow: "0 12px 40px rgba(20,16,40,.12)",
  width: "min(560px, 100%)", maxHeight: "86vh", display: "flex", flexDirection: "column", boxSizing: "border-box",
  color: INK, fontSize: 14, lineHeight: 1.5,
};
export const primaryBtn: CSSProperties = {
  borderRadius: 8, padding: "8px 18px", fontSize: 13.5, fontWeight: 600, cursor: "pointer", color: "#fff",
  background: ACC, border: "none", fontFamily: "inherit",
};
export const linkStyle: CSSProperties = { color: ACC, fontWeight: 600, cursor: "pointer", fontSize: 13, whiteSpace: "nowrap" };
export const KEYFRAMES = "@keyframes qkMcSpin{to{transform:rotate(360deg)}}";

export function Spinner({ size = 16 }: { size?: number }) {   // 浅色外壳里由 pixel.css 换成 3×3 像素绕圈
  return <span className="qk-spin-px" style={{ width: size, height: size, borderRadius: "50%", border: `2px solid ${LINE}`, borderTopColor: ACC,
    display: "inline-block", boxSizing: "border-box", animation: "qkMcSpin .8s linear infinite", flex: "0 0 auto" }} />;
}
export function CheckDot({ size = 18 }: { size?: number }) {
  return (
    <span style={{ width: size, height: size, borderRadius: "50%", background: OK, color: "#fff", display: "inline-flex",
      alignItems: "center", justifyContent: "center", flex: "0 0 auto" }}>
      <svg width={size * 0.62} height={size * 0.62} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="3.2"
        strokeLinecap="round" strokeLinejoin="round"><path d="M5 12.5l4.5 4.5L19 7.5" /></svg>
    </span>
  );
}

export default function MemoryCompactModal({ run, onClose, onViewAll, demo }: {
  run: () => Promise<any>;
  onClose: () => void;
  onViewAll?: () => void;   // 拿不到导航就不传：「看全部摘要」只关闭弹窗
  demo?: boolean;
}) {
  useLang();
  const [phase, setPhase] = useState<Phase>("loading");
  const [step, setStep] = useState(0);         // 0 读取 / 1 归纳 / 3 全部完成
  const [res, setRes] = useState<any>(null);
  const [errMsg, setErrMsg] = useState("");
  const [showAll, setShowAll] = useState(false);
  const alive = useRef(true);
  const timers = useRef<number[]>([]);

  const start = () => {
    timers.current.forEach((x) => window.clearTimeout(x)); timers.current = [];
    setPhase("loading"); setStep(0); setRes(null); setErrMsg(""); setShowAll(false);
    // 第一步（读库）很快：短暂停留后进入第二步，第二步转圈一直等到接口真的回来
    timers.current.push(window.setTimeout(() => { if (alive.current) setStep((s) => (s < 1 ? 1 : s)); }, 700));
    run().then((r: any) => {
      if (!alive.current) return;
      if (r?.error) { setErrMsg(String(r.error).replace(/[（(][A-Za-z_.]+[）)]\s*$/, "")); setPhase("error"); return; }   // 不露异常类名
      const n = Number(r?.conv_count) || 0;
      if (!n) { setRes(r || {}); setPhase("empty"); return; }
      setRes(r); setStep(3);   // 接口返回=三步都已在后端完成（存档在同一次调用里）
      timers.current.push(window.setTimeout(() => { if (alive.current) setPhase("done"); }, 650));
    }).catch((e: any) => {
      if (!alive.current) return;
      setErrMsg(String(e?.detail || e?.message || "") || t("整理失败，请重试")); setPhase("error");
    });
  };
  useEffect(() => {
    alive.current = true;
    start();
    return () => { alive.current = false; timers.current.forEach((x) => window.clearTimeout(x)); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  useEffect(() => {
    const k = (e: KeyboardEvent) => { if (e.key === "Escape") onClose(); };
    window.addEventListener("keydown", k);
    return () => window.removeEventListener("keydown", k);
  }, [onClose]);

  const convs: any[] = Array.isArray(res?.conversations) ? res.conversations : [];
  const shown = showAll ? convs : convs.slice(0, 8);
  const from = day(res?.covered_from), to = day(res?.covered_to);
  const pct = step >= 3 ? 100 : BAR[step] ?? 18;

  const head = (title: string, sub?: string) => (
    <div style={{ display: "flex", alignItems: "flex-start", gap: 12, padding: "20px 22px 0" }}>
      <div style={{ flex: 1, minWidth: 0 }}>
        <div style={{ fontSize: 16, fontWeight: 650 }}>{title}{demo && <span style={{ fontSize: 12, fontWeight: 500, color: INK3, marginLeft: 8 }}>{t("演示")}</span>}</div>
        {!!sub && <div style={{ fontSize: 13, color: INK3, marginTop: 3 }}>{sub}</div>}
      </div>
      <span onClick={onClose} role="button" aria-label={t("关闭")} style={{ cursor: "pointer", color: INK3, fontSize: 16, lineHeight: "22px" }}>✕</span>
    </div>
  );
  const foot = (children: any) => (
    <div style={{ display: "flex", alignItems: "center", gap: 14, padding: "14px 22px 18px", borderTop: `1px solid ${LINE}`, flexWrap: "wrap" }}>{children}</div>
  );

  return (
    <div style={overlayStyle} onClick={() => { if (phase !== "loading") onClose(); }}>
      <style>{KEYFRAMES}</style>
      <div style={boxStyle} onClick={(e) => e.stopPropagation()} role="dialog" aria-modal="true">
        {phase === "loading" && (<>
          {head(t("正在整理记忆"), t("把较早的对话归纳成要点，原对话不删"))}
          <div style={{ padding: "18px 22px 22px" }}>
            {STEPS.map((s, i) => {
              const st = step >= 3 || i < step ? "done" : i === step ? "doing" : "todo";
              return (
                <div key={s} style={{ display: "flex", alignItems: "center", gap: 12, padding: "9px 0" }}>
                  {st === "done" ? <CheckDot /> : st === "doing" ? <Spinner size={18} />
                    : <span style={{ width: 18, height: 18, borderRadius: "50%", border: `2px solid ${LINE}`, boxSizing: "border-box", flex: "0 0 auto" }} />}
                  <span style={{ fontSize: 14, color: st === "todo" ? INK3 : INK, fontWeight: st === "doing" ? 600 : 400 }}>{t(s)}</span>
                  {st === "doing" && i === 1 && <span style={{ fontSize: 12.5, color: INK3 }}>{t("旧对话多时要一两分钟")}</span>}
                </div>
              );
            })}
            <div className="qk-pxbar" style={{ height: 4, borderRadius: 99, background: "#f1eff6", marginTop: 14, overflow: "hidden" }}>{/* 浅色外壳=像素条 */}
              <div style={{ height: "100%", width: `${pct}%`, ["--pw" as any]: `${pct}%`, background: ACC, borderRadius: 99, transition: "width .5s ease" }} />
            </div>
          </div>
        </>)}

        {phase === "done" && (<>
          {head(t("整理了 {n} 段对话").replace("{n}", String(Number(res?.conv_count) || convs.length)),
            from || to ? `${from}${to && to !== from ? ` ~ ${to}` : ""}` : undefined)}
          <div style={{ padding: "14px 22px 16px", overflowY: "auto", minHeight: 0 }}>
            {!!convs.length && (
              <div style={{ marginBottom: 14 }}>
                {shown.map((c: any, i: number) => (
                  <div key={c.id ?? i} style={{ display: "flex", gap: 10, alignItems: "baseline", padding: "7px 0", borderTop: i ? `1px solid ${LINE}` : "none", fontSize: 13.5 }}>
                    <span style={{ fontWeight: 600, flex: "0 0 auto", minWidth: 50 }}>{c.agent_name || c.agent || ""}</span>
                    <span style={{ flex: 1, minWidth: 0, color: INK2, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{c.title ? td(String(c.title)) : t("（无标题）")}</span>
                    <span style={{ flex: "0 0 auto", color: INK3, fontSize: 12.5, fontVariantNumeric: "tabular-nums" }}>{day(c.last_at)}</span>
                  </div>
                ))}
                {convs.length > 8 && (
                  <div onClick={() => setShowAll((v) => !v)} style={{ ...linkStyle, padding: "8px 0 0", borderTop: `1px solid ${LINE}` }}>
                    {showAll ? t("收起") : t("还有 {n} 段").replace("{n}", String(convs.length - 8))}
                  </div>
                )}
              </div>
            )}
            <div style={{ fontSize: 13, fontWeight: 600, color: INK2, marginBottom: 6 }}>{t("归纳出的要点")}</div>
            <div style={{ fontSize: 13.5, color: INK, whiteSpace: "pre-wrap", lineHeight: 1.7, maxHeight: 240, overflowY: "auto",
              background: "#f8f7fb", borderRadius: 10, padding: "10px 12px" }}>{res?.summary || "—"}</div>
          </div>
          {foot(<>
            <span style={{ fontSize: 12.5, color: INK3, flex: "1 1 180px" }}>{t("原对话全部保留，没有删除")}</span>
            <span className="qk-link" style={linkStyle} onClick={() => { onClose(); onViewAll?.(); }}>{t("看全部摘要")}</span>
            <button style={primaryBtn} onClick={onClose}>{t("完成")}</button>
          </>)}
        </>)}

        {phase === "empty" && (<>
          {head(t("暂时没有要整理的"))}
          <div style={{ padding: "12px 22px 20px", fontSize: 14, color: INK2, lineHeight: 1.7 }}>
            {res?.note ? td(String(res.note)) : t("没有需要整理的旧对话")}
          </div>
          {foot(<><span style={{ flex: 1 }} /><button style={primaryBtn} onClick={onClose}>{t("完成")}</button></>)}
        </>)}

        {phase === "error" && (<>
          {head(t("这次没整理成"))}
          <div style={{ padding: "12px 22px 20px", fontSize: 14, color: WARN, lineHeight: 1.7 }}>{td(errMsg)}</div>
          {foot(<>
            <span style={{ fontSize: 12.5, color: INK3, flex: "1 1 180px" }}>{t("没有改动任何对话，可以放心再试")}</span>
            <span className="qk-link" style={{ ...linkStyle, color: INK2 }} onClick={onClose}>{t("关闭")}</span>
            <button style={primaryBtn} onClick={start}>{t("再试一次")}</button>
          </>)}
        </>)}
      </div>
    </div>
  );
}

/** 演示态的整理结果（无后端时用·带「演示」标记）：等一会儿再回，和真调用一样走完三步。 */
export const demoCompact = (): Promise<any> => new Promise((resolve) => window.setTimeout(() => resolve({
  ok: true, conv_count: 11, older_than_days: 30, covered_from: "2026-07-02T09:12:00", covered_to: "2026-08-28T17:40:00",
  conversations: [
    ["Aria", "华东区三家客户的季度报价", "2026-07-02"], ["Iris", "老客户回访名单与话术", "2026-07-05"],
    ["Atlas", "6 月经营周报复盘", "2026-07-09"], ["Nova", "团队晨会纪要", "2026-07-14"],
    ["Esther", "下周出差行程安排", "2026-07-21"], ["Aria", "新品试用装申请流程", "2026-07-30"],
    ["Ann", "官网咨询高频问题整理", "2026-08-06"], ["Iris", "投诉跟进：配送延误", "2026-08-12"],
    ["Atlas", "库存周转与补货建议", "2026-08-19"], ["Nova", "月度目标对齐", "2026-08-24"],
    ["Esther", "季度董事会材料清单", "2026-08-28"],
  ].map(([a, ti, d], i) => ({ id: i + 1, agent_name: a, title: ti, last_at: `${d}T10:00:00` })),
  summary: "1）主要话题\n· 华东区三家客户季度报价与账期\n· 老客户回访与投诉跟进（配送延误）\n· 6 月经营复盘、库存周转\n\n2）达成的结论\n· 回访名单按近 90 天未下单优先\n· 补货节奏改为每周二统一下单\n\n3）待跟进事项\n· 配送延误客户本周内回电确认\n· 季度董事会材料 9 月 5 日前备齐",
}), 2400));
