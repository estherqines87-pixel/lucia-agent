// 对话中枢「思考中」气泡（发录屏 → 样板 → 落地·改浅色气泡同形·放在回复将出现的位置）：上行灰字=刚做完的事，下行=正在做
// 的事。每一步都来自真实信号（分诊结果 plan 帧 / 同事完成 task_done 帧），不放假进度；换步骤：旧字模糊上移淡出、新字从
// 下浮上；胶囊宽度弹簧跟随；左侧 3×3 像素点阵变图案（AI 专属紫粉蓝）。
import { useEffect, useLayoutEffect, useRef, useState } from "react";

const PATS = [0b111101111, 0b010111010, 0b101010101, 0b111000111, 0b100010001, 0b001010100,
  0b110110000, 0b011011000, 0b000011011, 0b000110110, 0b010101010, 0b111111111];
const COLS = ["#7c3aed", "#9333ea", "#db2777", "#8b5cf6", "#4f46e5", "#2563eb"];   // 浅底上用深一档的紫粉蓝

function Pix() {
  const [n, setN] = useState(0);
  useEffect(() => {
    let reduce = false;
    try { reduce = window.matchMedia("(prefers-reduced-motion: reduce)").matches; } catch { /* 忽略 */ }
    if (reduce) return;
    const id = window.setInterval(() => setN((v) => v + 1), 130);
    return () => window.clearInterval(id);
  }, []);
  const p = PATS[n % PATS.length], c = COLS[Math.floor(n / 3) % COLS.length];
  return (
    <span className="ti-pix" style={{ ["--pc" as any]: c }} aria-hidden="true">
      {Array.from({ length: 9 }, (_, k) => <i key={k} className={p & (1 << (8 - k)) ? "on" : ""} />)}
    </span>
  );
}

// 文字交替：新字入场、旧字留 400ms 做离场
function useSwap(text: string) {
  const [list, setList] = useState<Array<{ id: number; text: string; leaving: boolean }>>([{ id: 0, text, leaving: false }]);
  const seq = useRef(0);
  useEffect(() => {
    setList((l) => {
      const cur = l.find((x) => !x.leaving);
      if (cur && cur.text === text) return l;
      seq.current += 1;
      return [...l.filter((x) => !x.leaving).map((x) => ({ ...x, leaving: true })), { id: seq.current, text, leaving: false }];
    });
    const t = window.setTimeout(() => setList((l) => l.filter((x) => !x.leaving)), 420);
    return () => window.clearTimeout(t);
  }, [text]);
  return list;
}

export default function ThinkIsland({ prev, cur }: { prev: string; cur: string }) {
  const prevL = useSwap(prev), curL = useSwap(cur);
  const box = useRef<HTMLDivElement>(null);
  const [w, setW] = useState<number | undefined>(undefined);
  useLayoutEffect(() => {   // 宽度跟随最新两行里较宽的一行（弹簧过渡在 CSS）
    const el = box.current; if (!el) return;
    const spans = Array.from(el.querySelectorAll<HTMLElement>(".ti-line > span:not(.leave)"));
    const need = Math.max(0, ...spans.map((s) => s.scrollWidth)) + 34;
    setW(need);
  }, [prev, cur]);
  return (
    <div ref={box} className="ti" style={w ? { width: w } : undefined} role="status" aria-live="polite">
      <div className="ti-line ti-prev">{prevL.map((x) => <span key={x.id} className={x.leaving ? "leave" : "enter"}>{x.text}</span>)}</div>
      <div className="ti-line ti-cur">{curL.map((x) => (
        <span key={x.id} className={x.leaving ? "leave" : "enter"}>{!x.leaving && <Pix />}{x.text}</span>
      ))}</div>
    </div>
  );
}
