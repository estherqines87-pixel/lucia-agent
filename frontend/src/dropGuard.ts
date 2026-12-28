// 整个窗口兜底：文件拖到放置区以外的地方松手，浏览器 / 桌面窗口的默认动作是「打开这个文件」——整个界面被换成那张图 / 那
// 段视频，桌面端还会把窗口导航到 file:///…（主进程 will-navigate 守卫另有一道·见 electron/main.cjs）。这里在 window 上
// 接管带文件的拖放：
//   - 放置区（对话中枢、知识库上传区等）自己的 onDragOver 先 preventDefault → 这里看到 defaultPrevented 就不管（它们照常收文件）；
//   - 别处：拦下默认动作，光标显示「不能放这里」（dropEffect=none），松手什么也不发生；
//   - 只管带文件的拖动（types 里有 "Files"）：拖一段文字进输入框照旧；看得见的原生文件选择框（input[type=file]）照旧能直接放。
// 纯逻辑 + 一个安装函数（node 对拍：test_b10_chat_drop）。

/** 这次拖动里有没有文件（DataTransfer.types 在 Chromium 是数组、在老 Safari 是 DOMStringList——两种都认）。 */
export function hasFiles(dt: { types?: ArrayLike<string> | null } | null | undefined): boolean {
  const ty = dt?.types;
  if (!ty) return false;
  for (let i = 0; i < ty.length; i++) if (ty[i] === "Files") return true;
  return false;
}

/** 目标是看得见的原生文件选择框（浏览器自己会把文件放进去·不能拦）。 */
export function isNativeFileInput(t: any): boolean {
  return !!t && typeof t === "object" && String(t.tagName || "").toUpperCase() === "INPUT" && String(t.type || "").toLowerCase() === "file";
}

type DragLike = { dataTransfer?: any; defaultPrevented?: boolean; target?: any; preventDefault: () => void };

/** dragenter / dragover：别处的文件拖动 → 接管默认动作 + 光标「不能放」。返回是否接管了（测试用）。 */
export function guardOver(e: DragLike): boolean {
  if (!hasFiles(e.dataTransfer) || e.defaultPrevented || isNativeFileInput(e.target)) return false;
  e.preventDefault();
  try { if (e.dataTransfer) e.dataTransfer.dropEffect = "none"; } catch { /* 只读时忽略 */ }
  return true;
}

/** drop：放置区没处理的文件放下 → 拦下（不让窗口去打开它）。返回是否拦了。 */
export function guardDrop(e: DragLike): boolean {
  if (!hasFiles(e.dataTransfer) || e.defaultPrevented || isNativeFileInput(e.target)) return false;
  e.preventDefault();
  return true;
}

let _off: (() => void) | null = null;
/** 装到 window（重复调用只装一次）。返回卸载函数。 */
export function installDropGuard(w: Window = window): () => void {
  if (_off) return _off;
  const over = (e: Event) => { guardOver(e as unknown as DragLike); };
  const drop = (e: Event) => { guardDrop(e as unknown as DragLike); };
  w.addEventListener("dragenter", over);
  w.addEventListener("dragover", over);
  w.addEventListener("drop", drop);
  _off = () => {
    w.removeEventListener("dragenter", over);
    w.removeEventListener("dragover", over);
    w.removeEventListener("drop", drop);
    _off = null;
  };
  return _off;
}
