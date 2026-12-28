// 全站「复制」唯一助手。
// 原来 11 处写 `try { navigator.clipboard.writeText(x); 提示「已复制」 } catch {…}`——writeText 返回 Promise，
// catch 只捕同步异常：权限被拒（http 明文 / iframe / 策略禁用）时先提示「已复制」、再抛未处理 rejection，
// 还被 crashReport 自动上报成一条错误。这里 await 它，不行再退回选区复制；返回 true/false，由调用方决定提示文案。
export async function copyText(text: string): Promise<boolean> {
  const s = String(text ?? "");
  try {
    if (typeof navigator !== "undefined" && navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(s);
      return true;
    }
  } catch { /* 非安全上下文 / 权限被拒：退回选区复制 */ }
  try {
    if (typeof document === "undefined") return false;
    const ta = document.createElement("textarea");
    ta.value = s; ta.setAttribute("readonly", "");
    ta.style.position = "fixed"; ta.style.opacity = "0"; ta.style.pointerEvents = "none";
    document.body.appendChild(ta); ta.select();
    const ok = document.execCommand("copy");
    ta.remove();
    return !!ok;
  } catch { return false; }
}
