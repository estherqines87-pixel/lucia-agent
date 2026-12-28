// 设置页「待你处理的业务做法」+「与公司规矩冲突的记忆」——老板专属。同事在对话里说到的业务做法（怎么对待客户 / 合同 / 钱
// / 交期 / 审批 / 对外口径）不会被记成记忆照着办，定成公司规矩（可改写·存成企业记忆里的一条规矩）/ 这样不对·纠正（给那
// 位同事一条固定模板的提醒）/ 忽略。下半块：个人记忆 / 相处习惯和公司规矩冲突的记录——那一条已不再带给 AI；个人记忆的原
// 文这里不显示（只有本人看得到），只说是谁、哪一类、涉及什么话题、和哪条规矩冲突；老板可以点「不算冲突」让它照常带上。
// 后端 poc_pharma/memory_guard_api.py（shared/memory_guard）。只被 2.0 外壳 LiquidApp 引用；外观用设置页同一套卡片 / 行
// / 按钮。读失败三态：旧后端没有这组接口（404）→ 提示升级；其它失败 / 后端回 error → 「暂时读不到」+ 重试；读到才显示——
// 读不到绝不显示成「没有待处理的」。
import { useEffect, useState } from "react";
import { api } from "./api";
import { colon, t, td, tf } from "./i18n";
import { uiConfirm } from "./confirm";
import { LoadFail, loadErrMsg } from "./panelState";

type Ui = { Section: any; Row2: any; Btn2: any; Badge: any; T: any; dark: boolean };
type Practice = {
  id: number; who: string; summary: string; quote: string; status: string; seen_count: number; via: string;
  created: string; decided?: string; can_remind: boolean; delivered?: boolean | null;
};
type Conflict = {
  id: number; kind: "memory" | "habit"; scope: "company" | "personal"; who: string; topics: string; rule: string;
  rule_source: string; via: string; created: string; text: string;
};

const STATUS: Record<string, [string, string]> = {
  adopted: ["已定成公司规矩", "g"], corrected: ["已纠正", "y"], ignored: ["已忽略", "n"],
};
const KIND: Record<string, string> = { memory: "个人记忆", habit: "相处习惯" };

const DEMO = {
  enabled: { practice: true, skip_watch: true, conflict: true },
  practices: [
    { id: 1, who: "Ella Brooks", summary: "发合同前一般不给法务看", quote: "以后合同我一般直接发，不给法务看", status: "pending", seen_count: 2, via: "rule", created: "2026-11-19 10:20", can_remind: true },
    { id: 2, who: "Leo Parker", summary: "客户问交期都说下周能到", quote: "以后客户问交期我都说下周能到", status: "pending", seen_count: 1, via: "rule", created: "2026-11-19 15:02", can_remind: true },
  ],
  decided: [
    { id: 3, who: "Ella Brooks", summary: "给客户的报价单发出前先让经理看一眼", quote: "", status: "adopted", seen_count: 1, via: "judge", created: "2026-11-18 09:11", decided: "2026-11-18 11:30", can_remind: true },
  ],
  conflicts: [
    { id: 1, kind: "memory", scope: "personal", who: "Leo Parker", topics: "合同、法务合规", rule: "合同发出前必须先给法务看", rule_source: "公司规矩（企业记忆）", via: "rule", created: "2026-11-19 16:40", text: "" },
  ],
  limits: { day_cap: 20, text_max: 300 },
};

// 话题是后端按固定词表拼的（「合同、法务合规」）：逐个查词典，不靠运行时翻译
const topicsText = (s: string) => String(s || "").split("、").filter(Boolean).map((x) => td(x)).join(" · ");
const errText = (e: any, dflt: string) => (e?.detail ? td(String(e.detail)) : t(dflt));

export default function MemoryReviewSection({ ui, demo, ping }: { ui: Ui; demo: boolean; ping: (m: string) => void }) {
  const { Section, Row2, Btn2, Badge, T, dark } = ui;
  const [data, setData] = useState<any>(demo ? DEMO : null);
  const [state, setState] = useState<"" | "old" | "err">("");
  const [errMsg, setErrMsg] = useState("");
  const [busy, setBusy] = useState(false);
  const [editing, setEditing] = useState<number | null>(null);   // 正在把哪一条改写成规矩
  const [txt, setTxt] = useState("");
  const load = async () => {
    if (demo) { setData(DEMO); return; }
    try {
      const r: any = await api.memoryReview();
      // 库没就绪时后端回 200 + error（附空清单）——按读不到处理，别显示成「没有待处理的」
      if (r?.error) { setData(null); setState("err"); setErrMsg(String(r.error)); return; }
      setData(r); setState("");
    }
    catch (e: any) {
      if (e?.status === 404) setState((await api.backendAtLeast("1.3.75")) ? "err" : "old");
      else setState("err");
      setErrMsg(loadErrMsg(e));
    }
  };
  useEffect(() => { void load(); }, [demo]);   // load 只依赖 demo
  const run = async (fn: () => Promise<any>, ok: (r: any) => string) => {
    if (busy) return;
    if (demo) { ping(t("演示模式 · 登录后可用")); return; }
    setBusy(true);
    try { const r = await fn(); ping(ok(r)); await load(); }
    catch (e: any) { ping(errText(e, "操作失败，请重试")); }
    finally { setBusy(false); }
  };
  const practices: Practice[] = data?.practices || [];
  const decided: Practice[] = data?.decided || [];
  const conflicts: Conflict[] = data?.conflicts || [];
  const lim = data?.limits?.text_max || 300;
  const inp = { height: 32, borderRadius: 8, border: `1px solid ${dark ? "rgba(255,255,255,.2)" : "#dcd8e6"}`, background: "transparent", color: T.body, padding: "0 10px", fontSize: 13, flex: "1 1 240px", minWidth: 0, boxSizing: "border-box" } as const;
  const sub = { fontSize: 12.5, color: T.ink3, lineHeight: 1.6 } as const;
  // （⚪-2）：输入框预填的是同事的原话；写的是「可以不走某道流程」式的说法时后端不直接存，先回 need_confirm——这里多问一句，
  // 老板确认了才带 confirm 重发（规矩怎么定是老板的权力，所以不拦，只多问）。
  const adopt = async (p: Practice) => {
    const v = txt.trim();
    if (!v || busy) return;
    if (demo) { ping(t("演示模式 · 登录后可用")); return; }
    setBusy(true);
    try {
      let r: any = await api.memoryReviewDecide(p.id, "adopt", v);
      if (r?.need_confirm) {
        if (!(await uiConfirm(td(String(r.reason || "这条规矩写的是可以不走某一道流程（例如不必审批、不必给法务看、不用确认直接办）。保存后每位 AI 同事都会照它办——确认要这样定吗？"))))) return;
        r = await api.memoryReviewDecide(p.id, "adopt", v, true);
      }
      if (r?.ok === false) { ping(t("操作失败，请重试")); return; }
      setEditing(null);
      // 公司规矩到了上限后端直接不让加（报错里写明现状与上限）；兜底：万一存下来的这一条排在容量之外，照实说，不说成「每位同事都会按它来」
      ping(r?.over_cap ? t("已定成公司规矩，但公司规矩已超出容量，这一条暂不生效；请到上面「自动记忆」里删掉或精简前面的规矩") : t("已定成公司规矩，以后每位同事都会按它来"));
      await load();
    }
    catch (e: any) { ping(errText(e, "操作失败，请重试")); }
    finally { setBusy(false); }
  };

  return (
    <Section title={t("待你处理的业务做法")} extra={practices.length > 0 ? <span style={{ fontSize: 12.5, color: T.ink3 }}>{tf("{n} 条待处理", { n: practices.length })}</span> : null}>
      <div style={{ ...sub, padding: "0 0 8px" }}>
        {t("同事在对话里说到怎么对待客户、合同、钱、交期、审批、对外口径的做法时，AI 不会把它记成记忆照着办，先放在这里等你决定。你自己说的不受影响。")}
      </div>
      {/* 定成规矩的都会生效——把代价告诉老板（只说积分） */}
      <div style={{ ...sub, padding: "0 0 8px" }}>{t("公司规矩会带给每位 AI 同事的每一次回答：条数越多，每次回答越慢、消耗的积分也越多。建议把意思相近的合并成一条。")}</div>
      {state === "old" && <div style={{ fontSize: 13.5, color: T.ink3, padding: "8px 0" }}>{t("当前服务器版本暂不支持此功能，升级后即可使用")}</div>}
      {state === "err" && <LoadFail msg={errMsg} color={T.ink3} style={{ padding: "8px 0" }} onRetry={() => { setState(""); setErrMsg(""); void load(); }} />}
      {!data && !state && <div style={{ fontSize: 13.5, color: T.ink3, padding: "8px 0" }}>{t("正在读取…")}</div>}
      {data && data.enabled?.practice === false && <div style={{ ...sub, padding: "0 0 8px" }}>{t("这一项已关闭，不会再有新的进来；已有的照常可以处理")}</div>}
      {data && !practices.length && <div style={{ fontSize: 13.5, color: T.ink3, padding: "8px 0" }}>{t("没有待处理的业务做法")}</div>}
      {data && practices.map((p, i) => (
        <div key={p.id} data-practice={p.id} style={{ borderTop: i ? T.rowLine : "none", padding: "10px 0" }}>
          <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
            <Badge c="n">{td(p.who)}</Badge>
            <span style={{ flex: "1 1 220px", minWidth: 0, fontSize: 13.5, color: T.body, fontWeight: 600 }}>{td(p.summary)}</span>
            {p.seen_count > 1 && <Badge c="w">{tf("说过 {n} 次", { n: p.seen_count })}</Badge>}
            <span style={{ color: T.ink3, fontSize: 12, flex: "0 0 auto" }}>{p.created}</span>
          </div>
          {p.quote && <div style={{ ...sub, marginTop: 4 }}>{t("原话")}{colon()}{td(p.quote)}</div>}
          {editing === p.id ? (
            <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap", marginTop: 8 }}>
              <input value={txt} maxLength={lim} onChange={(e) => setTxt(e.target.value)} aria-label={t("公司规矩怎么写")}
                placeholder={t("把它写成一条公司规矩，例如：合同发出前必须先给法务看")}
                onKeyDown={(e) => { if (e.key === "Enter" && !(e.nativeEvent as any).isComposing) void adopt(p); }} style={inp} />
              <Btn2 primary onClick={() => void adopt(p)}>{t("保存为公司规矩")}</Btn2>
              <Btn2 onClick={() => setEditing(null)}>{t("取消")}</Btn2>
              <div style={{ flexBasis: "100%", ...sub, color: T.body }}>{t("这里预填的是同事的原话，请改成公司的说法后再保存。")}</div>
              <div style={{ flexBasis: "100%", ...sub }}>{t("保存后会成为企业记忆里的一条规矩，每位同事每次对话都会带上；可以在上面「自动记忆」里随时修改或删除。")}</div>
            </div>
          ) : (
            <div style={{ display: "flex", gap: 8, flexWrap: "wrap", marginTop: 8 }}>
              <Btn2 primary onClick={() => { setEditing(p.id); setTxt(p.summary); }}>{t("定成公司规矩")}</Btn2>
              <Btn2 onClick={async () => {
                const msg = p.can_remind ? tf("确认这样做不对？会给 {x} 发一条提醒：以后请按公司的规定办。", { x: td(p.who) })
                  : t("确认这样做不对？这位同事还没有绑定账号，提醒发不出去，需要你当面告诉他。");
                if (await uiConfirm(msg)) void run(() => api.memoryReviewDecide(p.id, "correct"),
                  (r) => (r?.delivered ? t("已提醒这位同事") : t("已记下；提醒没有发出去，请当面告诉这位同事")));
              }}>{t("这样不对，纠正")}</Btn2>
              <Btn2 onClick={() => void run(() => api.memoryReviewDecide(p.id, "ignore"), () => t("已忽略"))}>{t("忽略")}</Btn2>
            </div>
          )}
        </div>
      ))}
      {data && decided.length > 0 && (
        <div style={{ borderTop: T.rowLine, marginTop: 4, paddingTop: 8 }}>
          <div style={{ ...sub, paddingBottom: 4 }}>{t("最近处理过的")}</div>
          {decided.map((p, i) => (
            <Row2 key={p.id} i={i}>
              <Badge c={(STATUS[p.status] || STATUS.ignored)[1]}>{t((STATUS[p.status] || STATUS.ignored)[0])}</Badge>
              <span style={{ flex: 1, minWidth: 0, color: T.ink3, fontSize: 13, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{td(p.who)} · {td(p.summary)}</span>
              {p.status === "corrected" && p.delivered === false && <Badge c="w">{t("提醒没发出去")}</Badge>}
              <span style={{ color: T.ink3, fontSize: 12, flex: "0 0 auto" }}>{p.decided || ""}</span>
            </Row2>
          ))}
        </div>
      )}
      {data && (
        <div data-memory-conflicts style={{ borderTop: T.rowLine, marginTop: 10, paddingTop: 12 }}>
          <div style={{ fontSize: 14, fontWeight: 600 }}>{t("与公司规矩冲突的记忆")}</div>
          <div style={{ ...sub, padding: "4px 0 6px" }}>
            {t("个人记忆或相处习惯和公司规矩冲突时以公司规矩为准：冲突的那一条不再带给 AI 同事。个人记忆的原文只有本人看得到，这里只显示涉及的话题。")}
          </div>
          {data.enabled?.conflict === false && <div style={{ ...sub, padding: "0 0 6px" }}>{t("这一项已关闭，不会再比对；已有的记录照常可以处理")}</div>}
          {!conflicts.length && <div style={{ fontSize: 13.5, color: T.ink3, padding: "6px 0" }}>{t("没有和公司规矩冲突的记忆")}</div>}
          {conflicts.map((c, i) => (
            <div key={c.id} data-conflict={c.id} style={{ borderTop: i ? T.rowLine : "none", padding: "10px 0", display: "flex", gap: 8, alignItems: "flex-start", flexWrap: "wrap" }}>
              <div style={{ flex: "1 1 260px", minWidth: 0 }}>
                <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                  <Badge c="n">{c.scope === "company" ? t("公司级") : td(c.who)}</Badge>
                  <Badge c="n">{t(KIND[c.kind] || "个人记忆")}</Badge>
                  {c.topics && <span style={{ fontSize: 13, color: T.body }}>{t("涉及")}{colon()}{topicsText(c.topics)}</span>}
                  <span style={{ color: T.ink3, fontSize: 12 }}>{c.created}</span>
                </div>
                {c.text && <div style={{ fontSize: 13.5, color: T.body, marginTop: 4 }}>{td(c.text)}</div>}
                <div style={{ ...sub, marginTop: 4 }}>{t("冲突的规矩")}{colon()}{td(c.rule)}{c.rule_source ? `（${td(c.rule_source)}）` : ""}</div>
              </div>
              <Btn2 onClick={async () => {
                if (await uiConfirm(t("确认这一条不算冲突？之后会照常带给 AI 同事。"))) void run(() => api.memoryReviewDismiss(c.id), () => t("已改成照常带上"));
              }}>{t("不算冲突")}</Btn2>
            </div>
          ))}
        </div>
      )}
    </Section>
  );
}
