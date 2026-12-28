// 分段滑块（样板「分段切换」落地）：紫色滑块弹性滑到选中项，到位时被挤一下再回弹（果冻）。用于筛选/档位这类「几选一」：
// 价格状态、资料密级、字号、字幕语言等。键盘可 Tab 切到、回车/空格选中。
import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import "./segslide.css";   // 样式跟着组件走（手机版 / 旧版界面不引 buttons.css，原来分段滑块没有样式）

export default function SegSlide<K extends string>({ value, options, onChange, size, label, accent }: {
  value: K; options: Array<[K, ReactNode]>; onChange: (k: K) => void; size?: "sm"; label?: string; accent?: string;   // accent：各壳主题色（不给=紫色渐变）
}) {
  const box = useRef<HTMLDivElement>(null);
  const [ind, setInd] = useState<{ x: number; w: number } | null>(null);
  const [kick, setKick] = useState(0);
  const measure = () => {
    const b = box.current; if (!b) return;
    const el = Array.from(b.querySelectorAll<HTMLElement>("button[data-k]")).find((x) => x.dataset.k === value);
    if (el) setInd({ x: el.offsetLeft, w: el.offsetWidth });
  };
  useLayoutEffect(measure, [value, options.length]);   // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {   // 字号/语言切换导致选项变宽 → 跟着重量
    const b = box.current; if (!b || typeof ResizeObserver === "undefined") return;
    const ro = new ResizeObserver(() => measure());
    ro.observe(b);
    return () => ro.disconnect();
  }, [value]);   // eslint-disable-line react-hooks/exhaustive-deps
  return (
    <div ref={box} className={`qk-seg${size === "sm" ? " sm" : ""}`} role="radiogroup" aria-label={label}>
      {ind && <span className="qk-seg-ind" style={{ width: ind.w, transform: `translateX(${ind.x}px)` }}><i key={kick} className={kick ? "go" : ""} style={accent ? { background: accent } : undefined} /></span>}
      {options.map(([k, lb]) => (
        <button key={k || "_"} type="button" role="radio" aria-checked={k === value} data-k={k} className={k === value ? "on" : ""}
          onClick={() => { if (k !== value) { setKick((v) => v + 1); onChange(k); } }}>{lb}</button>
      ))}
    </div>
  );
}
