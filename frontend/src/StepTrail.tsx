// 对话中枢「一步步显示进度」：照 Claude 的样子——同事干活时，回答出来之前在思考胶囊下面逐步亮起「正在做什么」（最近 4 步
// ·完成打勾·失败标灰写「没成功」）；回答出来后收成一行「用了 N 步」，点开看全部。
// 步骤只来自后端 progress 帧（shared/progress 固定人话标签 + 同事显示名·这里只做三语翻译），不放假进度。
// 新旧两个对话界面共用（LiquidChat 浅色瓷面 / 深色；ChatHub 暖金老版），样式在 steps.css（只用灰阶，紫只给主按钮）。
import { useState } from "react";
import { t, tf, useLang } from "./i18n";
import "./steps.css";

export type Step = {
  key: string;                        // 件号:步骤号（多件事并行时各件的步骤号互不相干）
  kind: string;                       // think / route / tool / compute / reply
  phase: "start" | "ok" | "fail";
  label: string;                      // 固定中文标签（可能带 {x} / {n} 占位）
  who: string;                        // 哪位同事（显示名）
  x: string;                          // 「转给 {x}」的那位同事
  n: number;                          // 「第 {n} 次」
  i: number;                          // 第几件事（多任务并行）
};
export type StepTone = "light" | "dark" | "warm";

const KINDS = new Set(["think", "route", "tool", "compute", "reply"]);
const PHASES = new Set(["start", "ok", "fail"]);
const MAX_STEPS = 60;

/** 收一帧 → 新的步骤表（同一步按「件号:步骤号」原地更新，不重复加）。不是 progress 帧 / 坏帧 → 原样返回。 */
export function applyProgress(steps: Step[], f: any): Step[] {
  const p = f?.progress;
  if (!p || typeof p !== "object") return steps;
  const id = Number(p.id), kind = String(p.kind || ""), phase = String(p.phase || "");
  if (!Number.isInteger(id) || id <= 0 || !KINDS.has(kind) || !PHASES.has(phase) || typeof p.label !== "string" || !p.label) return steps;
  const i = Number.isInteger(Number(f.i)) ? Number(f.i) : 0;
  const key = `${i}:${id}`;
  const st: Step = { key, kind, phase: phase as Step["phase"], label: p.label, who: String(p.who || ""), x: String(p.x || ""),
    n: Number.isInteger(Number(p.n)) ? Number(p.n) : 0, i };
  const at = steps.findIndex((s) => s.key === key);
  if (at < 0) return [...steps, st].slice(-MAX_STEPS);
  const next = steps.slice();
  next[at] = st;
  return next;
}

// 「开始想 / 正在整理回复 / 写程序 / 改程序」是标记：不算进「用了 N 步」，后面有新步骤就算过去了
const isMark = (s: Step) => s.kind === "think" || s.kind === "reply" || (s.kind === "compute" && !s.n);
export const stepCount = (steps: Step[]): number => steps.filter((s) => !isMark(s)).length;

/** 回答出来后定稿：还挂着「进行中」的算完成（回答已经出来了）；一步实事都没有（只有标记）→ 不留（不显示「用了 0 步」）。 */
export function finalizeSteps(steps: Step[]): Step[] | undefined {
  if (!stepCount(steps)) return undefined;
  return steps.map((s) => (s.phase === "start" ? { ...s, phase: "ok" as const } : s));
}

/** 某件事最新的一步（多任务卡片上一行小字用）。 */
export function lastStepOf(steps: Step[], i: number): Step | undefined {
  for (let k = steps.length - 1; k >= 0; k--) if (steps[k].i === i && steps[k].kind !== "think") return steps[k];
  return undefined;
}

export function stepText(s: Step): string {
  return s.label.includes("{") ? tf(s.label, { x: s.x, n: s.n }) : t(s.label);
}

function StepRow({ s, last }: { s: Step; last: boolean }) {
  // 标记只在它是最后一步时转圈；实事步骤看自己的阶段
  const state = s.phase === "fail" ? "fail" : s.phase === "start" && (last || !isMark(s)) ? "run" : "ok";
  return (
    <div className={`qk-step ${state}`}>
      <span className="qk-step-ic" aria-hidden="true">{state === "ok" ? "✓" : state === "fail" ? "–" : <i />}</span>
      {!!s.who && <span className="qk-step-who">{s.who}</span>}
      <span className="qk-step-txt">{stepText(s)}</span>
      {state === "fail" && <span className="qk-step-note">{t("没成功")}</span>}
    </div>
  );
}

/** 进行中：最近 4 步。 */
export function StepTrail({ steps, tone = "light" }: { steps: Step[]; tone?: StepTone }) {
  useLang();
  if (!steps.length) return null;
  const vis = steps.slice(-4), lastKey = steps[steps.length - 1].key;
  return (
    <div className={`qk-steps qk-steps-${tone}`} role="status" aria-live="polite">
      {vis.map((s) => <StepRow key={s.key} s={s} last={s.key === lastKey} />)}
    </div>
  );
}

/** 回答出来后：一行「用了 N 步」，点开看全部。 */
export function StepSummary({ steps, tone = "light" }: { steps?: Step[]; tone?: StepTone }) {
  useLang();
  const [open, setOpen] = useState(false);
  const n = steps ? stepCount(steps) : 0;
  if (!steps || !n) return null;
  return (
    <div className={`qk-steps-sum qk-steps-${tone}`}>
      <button type="button" className="qk-steps-toggle" aria-expanded={open} onClick={() => setOpen((v) => !v)}>
        {tf("用了 {n} 步", { n })}<span className={`qk-steps-caret${open ? " on" : ""}`} aria-hidden="true">›</span>
      </button>
      {open && (
        <div className="qk-steps qk-steps-all">
          {steps.map((s) => <StepRow key={s.key} s={s} last={false} />)}
        </div>
      )}
    </div>
  );
}
