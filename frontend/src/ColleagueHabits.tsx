// 设置页「同事性格」（「开始」）——老板专属。每位同事一张：底色一句（人设里的基本性格·静态文案·所有客户一样）+ 养成的习
// 惯清单（依据 / 状态）+ 删除 / 锁定 / 手动加 / 重置。界面上没有开关。后端 poc_pharma/colleague_habits_api.py（
// shared/colleague_habits）。只被 2.0 外壳 LiquidApp 引用；老版两壳拷贝（LiquidModules / ModuleDetail）不碰。外观照设置
// 页同一套卡片 / 行 / 按钮（由 LiquidApp 传进来）。另导出：HabitsNotice（第一次用时提示一句·个人信息保护法的告知·提示过
// 不再弹）、habitText / habitBasis（个人资料页复用）。状态「试用」改叫「暂定」（「试用中 · 还剩 n 天转正」→「暂定 · 还
// 剩 n 天确认」）——计费的「30 天试用」已取消，同一个词容易让老板以为是收费试用；「观察中」（候选）不变，三段读起来是 观
// 察中 → 暂定 → 已养成。读库失败后端回 200 + error：如实说「暂时读不到」+ 重试，不再显示成「还没有养成习惯」；告知卡在
// 手机宽度改成顶部条（不挡输入框）。
import { useEffect, useState } from "react";
import { api, profileApi } from "./api";
import { t, td, tDemo, tf } from "./i18n";
import { uiConfirm } from "./confirm";
import AgentPixel from "./AgentPixel";
import { LoadFail, loadErrMsg } from "./panelState";

type Ui = { Section: any; Row2: any; Btn2: any; Badge: any; T: any; dark: boolean };
export type Habit = {
  id: number; agent: string; scope: "company" | "personal"; category: string; key: string; text: string;
  status: "candidate" | "trial" | "active"; source: "explicit" | "implicit" | "boss"; locked: boolean; stale: boolean;
  evidence_count: number; explicit_count: number; streak: number; evidence: { at: string; via: string; cue?: string }[];
  last_seen?: string | null; trial_days_left?: number | null;
};

// 底色一句：取自各位同事人设里的基本性格（静态文案）
const BASE: Array<[string, string, string]> = [
  ["orchestrator", "Nova", "干脆利落的统筹，先结论后细节，不啰嗦不和稀泥"],
  ["sales", "Aria", "热情爽快、行动力强的销售搭档"],
  ["client", "Iris", "细心温暖、记性极好的客户管家"],
  ["cockpit", "Atlas", "沉稳老练的数据控，直话直说，用数字说话"],
  ["concierge_in", "Ann", "客服窗口的值班主管，耐心周到（这里只算对内的样子，对外客服不养成）"],
  ["secretary", "Esther", "老板的私人秘书，听懂意图、用人话回禀"],
  ["*", "全体同事", "对所有同事都适用的习惯"],
];
export const HABIT_STATUS: Record<string, [string, string]> = { active: ["已养成", "g"], trial: ["暂定", "y"], candidate: ["观察中", "n"] };
export const HABIT_CATEGORY: Record<string, string> = {
  tone: "语气", length: "回答长短", format: "格式", address: "称呼", emoji: "表情用量",
  opening: "开场与结尾", proactive: "主动程度", timing: "时间习惯",
};
// 固定模板（与后端 shared/colleague_habits.SPECS 一字不差·界面按词典翻译；称呼 / 时间带原话里的名字或时间）
const HABIT_TEXT: Record<string, string> = {
  "tone:formal": "语气正式、稳重", "tone:casual": "语气轻松随意，像同事聊天", "tone:humor": "可以适当幽默、开开玩笑",
  "tone:serious": "严肃认真，不开玩笑", "length:short": "回答简短，先说重点", "length:detailed": "回答详细一些，多给细节和依据",
  "format:table": "适合对比、清单类的内容用表格呈现", "format:bullets": "用要点分条列出", "format:prose": "用连贯的段落说，少分条",
  "emoji:none": "不用表情符号", "emoji:some": "可以适当用表情符号", "opening:no_greeting": "开头不寒暄，直接进入正题",
  "opening:conclusion_first": "先给结论，再展开", "opening:no_followup": "结尾不追问「还需要什么」",
  "proactive:more": "主动提醒相关的待办和风险", "proactive:less": "不主动提醒，被问到再说", "timing:weekend": "周末不主动打扰",
};

export function habitText(h: Habit): string {
  const k = String(h.key || "");
  if (HABIT_TEXT[k]) return t(HABIT_TEXT[k]);
  if (k.startsWith("address:")) {
    const m = /「(.+?)」/.exec(h.text || "");
    return m ? tf("称呼对方「{x}」", { x: m[1] }) : td(h.text);
  }
  if (k.startsWith("timing:quiet:")) return tf("{x}不主动打扰", { x: td(String(h.text || "").replace(/不主动打扰$/, "")) });
  return td(h.text);   // 老板手动写的那一句
}

/** 依据（人话）：怎么学来的 + 最近一条线索与时间 + 暂定剩几天 / 淡出。 */
export function habitBasis(h: Habit): string {
  const parts: string[] = [];
  if (h.source === "boss") parts.push(t("老板手动加的"));
  else if (h.explicit_count > 0) parts.push(tf("明确说过 {n} 次", { n: h.explicit_count }));
  if (h.source !== "boss" && h.streak > 0) parts.push(tf("连续 {n} 次这样反应", { n: h.streak }));
  const last = (h.evidence || []).slice(-1)[0];
  if (last && h.source !== "boss") parts.push(`${t("最近")} ${String(last.at || "").slice(5, 10)}${last.cue ? `「${last.cue}」` : ""}`);
  if (h.status === "trial" && h.trial_days_left != null) parts.push(tf("暂定 · 还剩 {n} 天确认", { n: h.trial_days_left }));
  if (h.status === "candidate") {
    parts.push(h.explicit_count > 0 ? t("再明确说一次就记住") : tf("再有 {n} 次同样的反应就先暂定这样说", { n: Math.max(1, 5 - h.streak) }));
  }
  if (h.stale) parts.push(t("太久没印证 · 已不再带上"));
  return parts.join(" · ");
}

const DEMO = {
  enabled: true,
  agents: [
    { agent: "orchestrator", habits: [{ id: 1, agent: "orchestrator", scope: "company", category: "length", key: "length:short", text: "回答简短，先说重点", status: "active", source: "explicit", locked: false, stale: false, evidence_count: 2, explicit_count: 2, streak: 0, evidence: [{ at: "2026-11-10 09:12", via: "explicit", cue: "别这么啰嗦" }] }] },
    { agent: "sales", habits: [{ id: 2, agent: "sales", scope: "company", category: "format", key: "format:table", text: "适合对比、清单类的内容用表格呈现", status: "trial", source: "implicit", locked: false, stale: false, evidence_count: 5, explicit_count: 0, streak: 5, evidence: [{ at: "2026-11-11 15:40", via: "implicit", cue: "列个表" }], trial_days_left: 9 }] },
    { agent: "cockpit", habits: [{ id: 3, agent: "cockpit", scope: "company", category: "tone", key: "custom:demo", text: "说话可以幽默一点", status: "active", source: "boss", locked: true, stale: false, evidence_count: 1, explicit_count: 0, streak: 0, evidence: [] }] },
    { agent: "*", habits: [{ id: 4, agent: "*", scope: "company", category: "emoji", key: "emoji:none", text: "不用表情符号", status: "candidate", source: "explicit", locked: false, stale: false, evidence_count: 1, explicit_count: 1, streak: 0, evidence: [{ at: "2026-11-12 10:03", via: "explicit", cue: "你们别用表情" }] }] },
  ],
  categories: Object.entries(HABIT_CATEGORY).filter(([k]) => k !== "address").map(([key, name]) => ({ key, name })),
  limits: { per_colleague: 10, text_max: 60, trial_days: 14, fade_days: 120 },
};

const errText = (e: any, dflt: string) => (e?.detail ? td(String(e.detail)) : t(dflt));

export default function ColleagueHabitsSection({ ui, demo, ping }: { ui: Ui; demo: boolean; ping: (m: string) => void }) {
  const { Section, Row2, Btn2, Badge, T, dark } = ui;
  const [data, setData] = useState<any>(demo ? tDemo(DEMO) : null);   // E5-3：演示数据跟界面语言（只查词典·真实数据不经过）
  const [state, setState] = useState<"" | "old" | "err">("");
  const [adding, setAdding] = useState<string | null>(null);   // 正在给哪位同事加
  const [cat, setCat] = useState("tone");
  const [txt, setTxt] = useState("");
  const [busy, setBusy] = useState(false);
  const [errMsg, setErrMsg] = useState("");
  const load = async () => {
    if (demo) { setData(tDemo(DEMO)); return; }
    try {
      const r: any = await api.colleagueHabits();
      // 库没就绪时后端回 200 + error（附空清单）——按读不到处理，别显示成「还没有养成习惯」
      if (r?.error) { setData(null); setState("err"); setErrMsg(String(r.error)); return; }
      setData(r); setState("");
    }
    catch (e: any) {
      // 旧后端还没有这组接口（404）→ 提示升级（与 backendAtLeast 同口径：拿不到版本 = 按旧后端处理）
      if (e?.status === 404) setState((await api.backendAtLeast("1.3.73")) ? "err" : "old");
      else setState("err");
      setErrMsg(loadErrMsg(e));
    }
  };
  useEffect(() => { void load(); }, [demo]);   // load 只依赖 demo
  const run = async (fn: () => Promise<any>, ok: string) => {
    if (busy) return;
    if (demo) { ping(t("演示模式 · 登录后可用")); return; }
    setBusy(true);
    try { await fn(); ping(t(ok)); await load(); }
    catch (e: any) { ping(errText(e, "操作失败，请重试")); }
    finally { setBusy(false); }
  };
  const byAgent: Record<string, Habit[]> = {};
  for (const a of data?.agents || []) byAgent[a.agent] = a.habits || [];
  const total = Object.values(byAgent).reduce((n, l) => n + l.length, 0);
  const cats: { key: string; name: string }[] = data?.categories || DEMO.categories;
  const lim = data?.limits?.text_max || 60;
  const sel = { height: 32, borderRadius: 8, border: `1px solid ${dark ? "rgba(255,255,255,.2)" : "#dcd8e6"}`, background: "transparent", color: T.body, padding: "0 10px", fontSize: 13 } as const;

  return (
    <Section title={t("同事性格")} extra={total > 0 ? <Btn2 onClick={async () => {
      if (await uiConfirm(t("把所有同事养成的公司级习惯全部清掉、回到出厂？（每个人自己的不受影响）"))) void run(() => api.colleagueHabitsReset(""), "已全部重置");
    }}>{t("全部重置")}</Btn2> : null}>
      <div style={{ fontSize: 12.5, color: T.ink3, padding: "0 0 8px" }}>
        {t("底色不变，习惯随相处慢慢养成：只影响说话方式，不改变任何规则、价格和权限。群里说的记成公司习惯；私聊里说的只对说话人本人，各自在个人资料里查看和删除。")}
      </div>
      {state === "old" && <div style={{ fontSize: 13.5, color: T.ink3, padding: "8px 0" }}>{t("当前服务器版本暂不支持此功能，升级后即可使用")}</div>}
      {state === "err" && <LoadFail msg={errMsg} color={T.ink3} style={{ padding: "8px 0" }} onRetry={() => { setState(""); setErrMsg(""); void load(); }} />}
      {!data && !state && <div style={{ fontSize: 13.5, color: T.ink3, padding: "8px 0" }}>{t("正在读取…")}</div>}
      {data && data.enabled === false && <div style={{ fontSize: 12.5, color: T.ink3, padding: "0 0 8px" }}>{t("同事们暂时没有在养成新习惯，已有的照常可以查看和删除")}</div>}
      {data && BASE.map(([ak, name, base], gi) => {
        const list = byAgent[ak] || [];
        return (
          <div key={ak} data-habit-agent={ak} style={{ borderTop: gi ? T.rowLine : "none", padding: "12px 0 6px" }}>
            <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
              {ak !== "*" ? <AgentPixel agent={name} size={24} dark={dark} /> : <span style={{ width: 24, flex: "0 0 auto" }} />}
              <div style={{ flex: 1, minWidth: 0 }}>
                <div style={{ fontSize: 14, fontWeight: 600 }}>{t(name)}</div>
                <div style={{ fontSize: 12, color: T.ink3, marginTop: 1 }}>{t(base)}</div>
              </div>
              <Btn2 onClick={() => { setAdding(adding === ak ? null : ak); setTxt(""); }}>{t("手动加一条")}</Btn2>
              {list.length > 0 && <Btn2 onClick={async () => {
                if (await uiConfirm(tf("把 {x} 养成的公司级习惯全部清掉、回到出厂？（每个人自己的不受影响）", { x: t(name) }))) void run(() => api.colleagueHabitsReset(ak), "已重置");
              }}>{t("重置")}</Btn2>}
            </div>
            {!list.length && adding !== ak && <div style={{ fontSize: 12.5, color: T.ink3, padding: "6px 0 2px 34px" }}>{t("还没有养成习惯")}</div>}
            {list.map((h, i) => (
              <Row2 key={h.id} i={i}>
                <span style={{ width: 24, flex: "0 0 auto" }} />
                <div style={{ flex: 1, minWidth: 0 }}>
                  <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                    <Badge c="n">{t(HABIT_CATEGORY[h.category] || "说话方式")}</Badge>
                    <span style={{ fontSize: 13.5, color: h.stale ? T.ink3 : T.body }}>{habitText(h)}</span>
                    <Badge c={(HABIT_STATUS[h.status] || HABIT_STATUS.candidate)[1]}>{t((HABIT_STATUS[h.status] || HABIT_STATUS.candidate)[0])}</Badge>
                    {h.scope === "personal" && <Badge c="n">{t("只对你")}</Badge>}
                    {h.locked && <Badge c="n">{t("已锁定")}</Badge>}
                  </div>
                  <div style={{ fontSize: 12, color: T.ink3, marginTop: 3 }}>{habitBasis(h)}</div>
                </div>
                {h.status !== "candidate" && <Btn2 onClick={() => void run(() => api.colleagueHabitLock(h.id, !h.locked), h.locked ? "已解锁" : "已锁定")}>{h.locked ? t("解锁") : t("锁定")}</Btn2>}
                <Btn2 onClick={async () => { if (await uiConfirm(t("删掉这条习惯？"))) void run(() => api.colleagueHabitDelete(h.id), "已删除"); }}>{t("删除")}</Btn2>
              </Row2>
            ))}
            {adding === ak && (
              <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap", padding: "8px 0 4px 34px" }}>
                <select value={cat} onChange={(e) => setCat(e.target.value)} style={sel} aria-label={t("类别")}>
                  {cats.map((c) => <option key={c.key} value={c.key}>{t(HABIT_CATEGORY[c.key] || c.name)}</option>)}
                </select>
                <input value={txt} maxLength={lim} onChange={(e) => setTxt(e.target.value)} placeholder={t("例如：说话幽默一点")} aria-label={t("手动加一条")}
                  onKeyDown={(e) => { if (e.key === "Enter" && !(e.nativeEvent as any).isComposing && txt.trim()) void run(async () => { await api.colleagueHabitAdd(ak, cat, txt.trim()); setAdding(null); }, "已加上"); }}
                  style={{ ...sel, flex: "1 1 200px", minWidth: 0 }} />
                <Btn2 primary onClick={() => { if (txt.trim()) void run(async () => { await api.colleagueHabitAdd(ak, cat, txt.trim()); setAdding(null); }, "已加上"); }}>{t("保存")}</Btn2>
                <Btn2 onClick={() => setAdding(null)}>{t("取消")}</Btn2>
                <div style={{ flexBasis: "100%", fontSize: 12, color: T.ink3 }}>{t("只能写说话方式；涉及价格、折扣、返点、审批、权限、合规、对外承诺或身份的不会收")}</div>
              </div>
            )}
          </div>
        );
      })}
    </Section>
  );
}

/** 第一次用时提示一句（个人信息保护法的告知·不是开关）：点「知道了」或「去看看」后记在本人账号上，不再弹。 */
export function HabitsNotice({ openProfile }: { openProfile: () => void }) {
  const [show, setShow] = useState(false);
  useEffect(() => {
    let off = false;
    const tm = window.setTimeout(() => {
      profileApi.myHabits().then((r: any) => { if (!off && r?.notice) setShow(true); }).catch(() => { /* 旧后端没有这组接口 = 没这功能，不提示 */ });
    }, 2500);
    return () => { off = true; clearTimeout(tm); };
  }, []);
  if (!show) return null;
  const done = (open: boolean) => {
    setShow(false);
    profileApi.habitsNoticeSeen().catch(() => { /* 记不上下次再提示一次 */ });
    if (open) openProfile();
  };
  const btn = { height: 30, padding: "0 12px", borderRadius: 8, fontSize: 13, cursor: "pointer", fontWeight: 500 } as const;
  // 手机宽度：右下角的卡会挡住对话输入框 → 改成顶部一条
  const narrow = typeof window !== "undefined" && !!window.matchMedia?.("(max-width: 640px)").matches;
  const pos = narrow ? { left: 8, right: 8, top: 8 } : { right: 16, bottom: 16, width: "min(360px, calc(100vw - 32px))" };
  return (
    <div role="status" data-qk-habits-notice style={{ position: "fixed", ...pos, zIndex: 60,
      boxSizing: "border-box", background: "#fff", border: "1px solid #ebe9f1", borderRadius: 14, padding: narrow ? "10px 12px" : "14px 16px",
      boxShadow: "0 12px 32px rgba(20,16,40,.12)", fontSize: 13.5, color: "#18171d", animation: "qkUp .3s ease both" }}>
      <div style={{ lineHeight: 1.6 }}>{t("同事会慢慢记住你的说话习惯，可以在个人资料里查看和删除")}</div>
      <div style={{ display: "flex", gap: 8, justifyContent: "flex-end", marginTop: 10 }}>
        <button type="button" onClick={() => done(false)} style={{ ...btn, background: "#fff", border: "1px solid #d9d5e3", color: "#2a2733" }}>{t("知道了")}</button>
        <button type="button" onClick={() => done(true)} style={{ ...btn, background: "#6d28d9", border: "1px solid #6d28d9", color: "#fff", fontWeight: 600 }}>{t("去看看")}</button>
      </div>
    </div>
  );
}
