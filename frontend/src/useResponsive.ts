// ============================================================
// 统一响应式 hookw: 当前视口宽度（随 resize / 转屏更新）
//   isMobile / isTablet / isDesktop: 断点
//   hoverable: 设备是否真有鼠标悬停能力（手机=false → 把 hover 交互改成 tap）
// 内联样式组件按这些值切布局，避免 @media + !important 覆盖内联的繁琐。
// ============================================================
import { useState, useEffect } from "react";

const getW = () => (typeof window !== "undefined" ? window.innerWidth : 1280);
const getHover = () =>
  typeof window !== "undefined" && typeof window.matchMedia === "function"
    ? window.matchMedia("(hover: hover) and (pointer: fine)").matches
    : true;

export function useResponsive() {
  const [w, setW] = useState(getW);
  const [hoverable, setHoverable] = useState(getHover);
  useEffect(() => {
    const on = () => { setW(getW()); setHoverable(getHover()); };
    window.addEventListener("resize", on);
    window.addEventListener("orientationchange", on);
    return () => {
      window.removeEventListener("resize", on);
      window.removeEventListener("orientationchange", on);
    };
  }, []);
  return {
    w,
    hoverable,
    isMobile: w < 640,
    isTablet: w >= 640 && w < 1024,
    isDesktop: w >= 1024,
  };
}
