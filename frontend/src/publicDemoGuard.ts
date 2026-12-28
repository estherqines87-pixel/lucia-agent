// ============================================================
// 公开演示版断网闸（官网 demo 子域·npm run build:demo）演示版绝不向任何后端发请求：数据层本来就因为「没有后端地址」走内
//   置演示数据（api.ts 里地址在演示版强制为空），这里再兜一层——不管哪个组件漏判，fetch / XHR / sendBeacon / WebSocket /
//   EventSource 只放行同源的静态文件（GET / HEAD、路径里没有 /api/）和 data: / blob；其余一律当场失败、不出网。被拦下的
//   地址记在window.__qkDemoBlocked（只给自测看·不上报到任何地方）。必须是 main.tsx 的第一个 import（ES 模块按 import 顺
//   序求值：它先装好，后面任何模块顶层发请求都被拦）。正常构建 __PUBLIC_DEMO__ 恒为 false → 整个 if 在压缩阶段删掉，本
//   文件产物为空。
// ============================================================

if (__PUBLIC_DEMO__) {
  const blocked: string[] = [];
  try { (window as any).__qkDemoBlocked = blocked; } catch { /* ignore */ }
  const MSG = "Lucia public demo: network requests are disabled";
  const allowed = (raw: string, method?: string): boolean => {
    let u: URL;
    try { u = new URL(raw, window.location.href); } catch { return false; }
    if (u.protocol === "data:" || u.protocol === "blob:") return true;
    if (u.origin !== window.location.origin) return false;
    if (method && !/^(GET|HEAD)$/i.test(method)) return false;
    return !/\/api\//i.test(u.pathname);
  };
  const note = (raw: string, method?: string) => { try { if (blocked.length < 200) blocked.push(`${(method || "GET").toUpperCase()} ${String(raw).slice(0, 200)}`); } catch { /* ignore */ } };

  try {
    const origFetch = window.fetch.bind(window);
    window.fetch = ((input: RequestInfo | URL, init?: RequestInit) => {
      const raw = typeof input === "string" ? input : input instanceof URL ? input.href : (input as Request).url;
      const method = init?.method || (typeof input === "object" && !(input instanceof URL) ? (input as Request).method : "GET");
      if (!allowed(raw, method)) { note(raw, method); return Promise.reject(new TypeError(MSG)); }
      return origFetch(input as any, init);
    }) as typeof window.fetch;
  } catch { /* ignore */ }

  try {
    const XP = XMLHttpRequest.prototype;
    const origOpen = XP.open, origSend = XP.send;
    XP.open = function (this: XMLHttpRequest, method: string, url: string | URL, ...rest: any[]) {
      (this as any).__qkReq = [String(method || "GET"), String(url)];
      return (origOpen as any).call(this, method, url, ...rest);
    } as any;
    XP.send = function (this: XMLHttpRequest, body?: any) {
      const [method, url] = (this as any).__qkReq || ["GET", ""];
      if (!allowed(url, method)) {
        note(url, method);
        setTimeout(() => {
          try { this.dispatchEvent(new ProgressEvent("error")); } catch { /* ignore */ }
          try { this.dispatchEvent(new ProgressEvent("loadend")); } catch { /* ignore */ }
        }, 0);
        return;
      }
      return origSend.call(this, body);
    };
  } catch { /* ignore */ }

  try {
    const nav: any = navigator;
    if (typeof nav.sendBeacon === "function") {
      const origBeacon = nav.sendBeacon.bind(nav);
      nav.sendBeacon = (url: string, data?: any) => {
        if (!allowed(url, "POST")) { note(url, "BEACON"); return false; }
        return origBeacon(url, data);
      };
    }
  } catch { /* ignore */ }

  // 演示版里没有任何长连接：一律不许建
  try {
    const refuse = (kind: string) => function (url: string | URL) { note(String(url), kind); throw new Error(MSG); };
    (window as any).WebSocket = refuse("WS");
    (window as any).EventSource = refuse("SSE");
  } catch { /* ignore */ }
}

export {};
