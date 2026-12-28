// 内容变形（样板「审批操作」落地）：k 一变，旧内容模糊淡出、新内容模糊浮现，容器宽度弹簧跟随。用法：<Morph
// k={state}>{state === "pending" ? 按钮组 : 结果胶囊}</Morph>。同一个 k 下内容照常更新（不触发动画）。
import { useLayoutEffect, useRef, useState, type ReactNode } from "react";

export default function Morph({ k, children }: { k: string; children: ReactNode }) {
  const box = useRef<HTMLSpanElement>(null);
  const prevK = useRef(k);
  const prevNode = useRef<ReactNode>(children);
  const [leaving, setLeaving] = useState<Array<{ id: number; node: ReactNode }>>([]);
  const [w, setW] = useState<number | undefined>(undefined);
  useLayoutEffect(() => {
    const cur = box.current?.querySelector<HTMLElement>(":scope > .qk-morph-l:not(.leave)");
    if (prevK.current !== k) {
      const id = Date.now() + Math.random();
      const node = prevNode.current;
      setLeaving((l) => [...l, { id, node }]);
      window.setTimeout(() => setLeaving((l) => l.filter((x) => x.id !== id)), 380);
      prevK.current = k;
    }
    if (cur) setW(cur.scrollWidth);
    prevNode.current = children;
  });
  return (
    <span ref={box} className="qk-morph" style={w ? { width: w } : undefined}>
      {leaving.map((x) => <span key={x.id} className="qk-morph-l leave" aria-hidden="true">{x.node}</span>)}
      <span key={k} className="qk-morph-l enter">{children}</span>
    </span>
  );
}
