// Lucia·飞书控制台自动配置引擎（RPA）——注入桌面端内嵌 open.feishu.cn / open.larksuite.com 窗口运行。中英文后台都认（海
// 外 Lark 英文后台·按钮名取自 Lark 官方英文文档与截图），横幅跟随 Lucia 界面语言（中/英/马）。纯页面 JS·零依赖·数据驱动。
// 真登录逐页联调探明「六页八步」全锚点；权限/事件走**半自动**（飞书系统性防自动化，见下）。
//
// 为什么是 RPA 不是 API：飞书开放平台对「建应用/配权限/加事件/传头像/发布」全无服务端 API
// （application/v6 PATCH 只管卡片回调）。没 API 就只能模拟人点。
//
//  ① 按钮 id 基本为空、class 是通用组件库 ud__button--filled…（页面一堆会撞）→ **只能靠 innerText 文字精确匹配**。
//     飞书一改文案就碎——所以每个关键定位都要「找不到即停手+横幅引导手动」，绝不闷头点错。
//  ② 飞书是 React：`el.value='x'` 填了等于没填（提交是空）→ 必须 native setter + dispatch input 事件。
//  ③ 头像是 <input type=file>：浏览器铁律 JS 永不能塞文件 → 定为「客户手点」，引擎到这步跳过。
//  ④ 飞书防自动化实测边界：Monaco 编辑器（批量导入）6 招全挡；搜索框合成 input 不触发过滤；权限勾选懒加载不进 DOM（全自
//     动稳定只中 2/8）→ 权限/事件=半自动（引擎复制码+客户真实 Ctrl+V 粘贴，飞书搜索框对**真实粘贴**响应过滤——桌面全程验
//     证通过「已选(8)」）。
//  ⑤ 控制台跨页跳转会整页重载、引擎随之重载 → **全链自动跑的进度必须存 sessionStorage**（状态机），
//     每次加载驱动器接着上次的步骤继续，绝不能靠一口气 await 到底。
//
// Console 单步自测（联调用）：粘贴本文件得到全局 QKFeishu：
//   QKFeishu.createApp({name:'【测试·勿建】', desc:'联调验证'}, {submit:false})   // 只填不提交=安全
//   QKFeishu.startTest()   // 全链试跑：建"ZZLucia全链试跑-验完删"并走完 建应用→机器人→权限→…→发布
//   QKFeishu.stopAll()     // 停止全链自动跑

(function () {
  "use strict";

  // ────────────────────────── 原语 ──────────────────────────
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const clip = (s) => (s || "").replace(/\s+/g, " ").trim();

  // 进度上报：桌面端注入 window.__QK_RPA_EMIT(type,msg) 把进度回传主窗口 UI；没有就 console。
  function emit(type, msg) {
    try { if (typeof window.__QK_RPA_EMIT === "function") window.__QK_RPA_EMIT(type, msg); } catch (_) { /* ignore */ }
    console.log(`[LuciaRPA][${type}]`, msg);
  }

  const visible = (el) => !!(el && el.offsetParent !== null);

  // ── 语言（海外 Lark）──
  // 横幅文字跟 Lucia 界面语言（面板经 cfg.lang 传来）；横幅里引用的「后台按钮名」跟后台实际语言
  // （Lark 英文后台/飞书中文后台·飞书后台也可切英文）——客户照着字去找按钮，必须和屏幕上一致。
  const CFG = () => { try { return window.__QK_FEISHU_CFG || {}; } catch (_) { return {}; } };
  const UI = () => { const l = CFG().lang; return l === "en" || l === "ms" ? l : "zh"; };
  const L = (zh, en, ms) => (UI() === "en" ? en : UI() === "ms" ? (ms || en) : zh);
  const EN_MARK = /Create Custom App|Credentials & Basic Info|Permissions & Scopes|Events & Callbacks|Version Management|Add Features|Developer Console/;
  const ZH_MARK = /创建企业自建应用|凭证与基础信息|权限管理|事件与回调|版本管理与发布|添加应用能力|开发者后台/;
  function consoleZh() {
    try {
      const t = document.body ? (document.body.innerText || "") : "";
      if (EN_MARK.test(t)) return false;
      if (ZH_MARK.test(t)) return true;
    } catch (_) { /* ignore */ }
    return !/larksuite\.com$/.test(location.hostname);
  }
  // 横幅里引用的后台按钮/标签名：「中文」或 “English”
  const CL = (zh, en) => (consoleZh() ? `「${zh}」` : `“${en}”`);
  // ⚠️ 8.4 正确性修：页面文本必须**排除引擎自己的横幅**——横幅里列着权限码/事件名/回调地址，
  // 不排除的话 permsWait/eventsWait/webhookWait 会把自家提示当"页面上已经有了"→假通过放行。
  // 同步隐藏→读→恢复在同一个 JS 任务里完成，浏览器不会把隐藏态画出来（无闪烁）。
  const bodyText = () => {
    try {
      const bn = document.getElementById("__qk_rpa_banner");
      if (!bn) return document.body.innerText || "";
      const prev = bn.style.display;
      bn.style.display = "none";
      const t = document.body.innerText || "";
      bn.style.display = prev;
      return t;
    } catch (_) { try { return document.body.innerText || ""; } catch (__) { return ""; } }
  };

  // 按可见性 + 文字找元素（RPA 唯一可靠锚点）。exact=true 全等，否则包含。
  function elsByText(txt, { exact = true, sel = "button,[role=button],a,span,div" } = {}) {
    if (Array.isArray(txt)) { for (const x of txt) { const r = elsByText(x, { exact, sel }); if (r.length) return r; } return []; }
    const t = clip(txt);
    return [...document.querySelectorAll(sel)].filter((el) => {
      if (!visible(el)) return false;
      if (el.closest && el.closest("#__qk_rpa_banner")) return false;  // 自家横幅永不当页面锚点
      const own = clip(el.innerText);
      return exact ? own === t : own.includes(t);
    });
  }

  // 找「文字精确匹配、且是最深层」的可点元素。
  // 外层包装 div 的 innerText 和按钮一模一样（如DIV.app-list-panel 包着「创建企业自建应用」按钮），按"最短文字"排序碰平手
  // 会选中包装层——事件打在包装层上真按钮收不到。改成取**最深层**（不包含其它候选的那个）。
  function clickableByText(txt, opts = {}) {
    if (Array.isArray(txt)) { for (const x of txt) { const el = clickableByText(x, opts); if (el) return el; } return null; }
    const cands = elsByText(txt, opts);
    if (!cands.length) return null;
    const deep = cands.filter((el) => !cands.some((o) => o !== el && el.contains(o)));
    const el = deep[0] || cands[0];
    return el.closest("button,[role=button],a") || el;
  }

  // 轮询等待：pred() 返回真值即 resolve 该值；超时抛错。
  async function waitFor(pred, { timeout = 10000, gap = 200, what = "元素" } = {}) {
    const t0 = Date.now();
    for (;;) {
      let v;
      try { v = pred(); } catch (_) { v = null; }
      if (v) return v;
      if (Date.now() - t0 > timeout) throw new Error(`等待超时：${what}`);
      await sleep(gap);
    }
  }

  // 判断桥（Jev·经桌面主进程→面板→后端）：引擎按原文找不到时的第二道眼。拿不到就 null。
  async function judge(kind, payload) {
    try {
      if (typeof window.__QK_JUDGE !== "function") return null;
      const r = await window.__QK_JUDGE(kind, payload);
      return r && r.ok ? r : null;
    } catch (_) { return null; }
  }
  // 页面可见文字（排除自家横幅）——给判断用，截 3000 字
  function pageText() {
    try {
      const b = document.getElementById("__qk_rpa_banner");
      const was = b ? b.style.display : "";
      if (b) b.style.display = "none";
      const t = (document.body.innerText || "").replace(/\s+/g, " ").slice(0, 3000);
      if (b) b.style.display = was;
      return t;
    } catch (_) { return ""; }
  }
  // 飞书改了按钮措辞时的兜底：把页面可见按钮文字列出来，让判断模型按「要做的事」选一个。
  // 只在原文精确匹配失败后才问；选中的仍走引擎自己的真实点击链。拿不准 → null（原路报错）。
  async function clickableByIntent(intent, { sel = "button,[role=button],a" } = {}) {
    const els = [...document.querySelectorAll(sel)].filter((el) => visible(el) && !(el.closest && el.closest("#__qk_rpa_banner")));
    const texts = els.map((el) => clip(el.innerText)).map((t) => t.slice(0, 60));
    const cands = [], map = [];
    texts.forEach((t, i) => { if (t && !cands.includes(t) && cands.length < 40) { cands.push(t); map.push(i); } });
    if (!cands.length) return null;
    const r = await judge("pick", { intent, candidates: cands });
    if (!r || typeof r.index !== "number" || r.index < 0 || r.index >= cands.length) return null;
    const el = els[map[r.index]];
    emit("debug", `[judge] 「${intent}」原文没找到 → 判断模型选了「${cands[r.index]}」`);
    return el.closest("button,[role=button],a") || el;
  }

  // 原文精确匹配等到超时 → 问一次判断模型（按意图选按钮）→ 还没有才抛。intent 缺省就是按钮文字本身。
  const waitText = async (txt, opts = {}) => {
    try {
      return await waitFor(() => clickableByText(txt, opts), { what: `按钮「${[].concat(txt).join(" / ")}」`, ...opts });
    } catch (e) {
      const el = await clickableByIntent(opts.intent || `点「${[].concat(txt)[0]}」`, opts);
      if (el) return el;
      throw e;
    }
  };

  // React 受控输入：普通赋值不触发 React state，必须走原型链 native setter + input 事件。
  function fillReact(el, value) {
    if (!el) return false;
    const proto = el.tagName === "TEXTAREA"
      ? window.HTMLTextAreaElement.prototype
      : window.HTMLInputElement.prototype;
    const setter = Object.getOwnPropertyDescriptor(proto, "value").set;
    setter.call(el, value);
    el.dispatchEvent(new Event("input", { bubbles: true }));
    el.dispatchEvent(new Event("change", { bubbles: true }));
    return true;
  }

  // 在「包含 labelText 的那一块」里找 buttonText 按钮——用于一排能力/权限里精确点对那一行。
  function buttonInBlockWith(labelText, buttonText) {
    const labels = [].concat(labelText).map(clip);
    const all = [].concat(buttonText).flatMap((t) => elsByText(t, { exact: true }));
    // 包装层 div 的文字和按钮一样，只取最深层（不包含其它候选的那个），否则点在包装层中心=点空
    const btns = all.filter((el) => !all.some((o) => o !== el && el.contains(o)));
    let best = null, bestLen = Infinity;
    for (const b of btns) {
      let node = b;
      for (let i = 0; i < 6 && node; i++) {
        node = node.parentElement;
        const txt = node ? clip(node.innerText) : "";
        if (node && labels.some((l) => txt.includes(l))) {
          if (txt.length < bestLen) { best = b; bestLen = txt.length; }   // 离标签最近的块（卡片）里的按钮
          break;
        }
      }
    }
    return best ? (best.closest("button,[role=button],a") || best) : null;
  }

  // 标签就近找输入框：先找「innerText 含 labelText 的最贴身节点」，再逐级往上找块内第一个可见 input/textarea。
  // （飞书表单 label 没 for 属性、input 没 name——只能按视觉邻近关系找。）
  function fieldNearLabel(labelText, kind) {
    if (Array.isArray(labelText)) { for (const x of labelText) { const r = fieldNearLabel(x, kind); if (r) return r; } return null; }
    const labels = elsByText(labelText, { exact: false, sel: "label,div,span,p" })
      .sort((a, b) => clip(a.innerText).length - clip(b.innerText).length);
    for (const lab of labels.slice(0, 4)) {
      let node = lab;
      for (let i = 0; i < 6 && node; i++) {
        node = node.parentElement;
        if (!node) break;
        const el = [...node.querySelectorAll(kind)].find((e) => visible(e) && !/搜索|Search/i.test(e.placeholder || ""));
        if (el) return el;
      }
    }
    return null;
  }

  // 标签就近读值：优先 input.value；值可能不在 input 而是文本节点（复制型展示）→ 在块文本里抓 token 样式串。
  function valueNearLabel(labelText) {
    const el = fieldNearLabel(labelText, "input");
    if (el && el.value && clip(el.value)) return clip(el.value);
    const labels = elsByText(labelText, { exact: false, sel: "label,div,span,p" })
      .sort((a, b) => clip(a.innerText).length - clip(b.innerText).length);
    for (const lab of labels.slice(0, 4)) {
      let node = lab;
      for (let i = 0; i < 5 && node; i++) {
        node = node.parentElement;
        if (!node) break;
        const m = (node.innerText || "").replace(labelText, "").match(/[A-Za-z0-9_-]{16,}/);
        if (m) return m[0];
      }
    }
    return "";
  }

  // 调试快照：找不到锚点时把页面可见按钮/输入框吐给 Console+主窗口——把它交给技术支持就能修选择器。
  function snapshot(tag) {
    try {
      const btns = [...document.querySelectorAll("button,[role=button]")]
        .filter(visible).map((el) => clip(el.innerText)).filter(Boolean).slice(0, 40);
      const inputs = [...document.querySelectorAll("input,textarea")].filter(visible)
        .map((el) => `${el.tagName.toLowerCase()}:${el.type || ""}:${clip(el.placeholder || "")}${el.readOnly ? ":RO" : ""}`)
        .slice(0, 25);
      emit("debug", `[${tag}] 按钮=${JSON.stringify(btns)} 输入框=${JSON.stringify(inputs)}`);
    } catch (_) { /* ignore */ }
  }

  // 真实点击（8.2 三级火箭）：
  //  ① 首选：主进程 sendInputEvent 在元素坐标发**受信任的真实鼠标事件**（isTrusted=true，与手点
  //     无区别，飞书拦不了）——桥 __QK_REAL_CLICK 由 feishu_preload 暴露。
  //  ② 兜底：合成 pointer/mouse 事件序列，打在坐标点**真实命中的元素**上（elementFromPoint，不是文字节点的包装层——试跑过
  //     包装层收不到事件）。
  //  ③ 再兜底：el.click()。
  // 注意：点前把元素滚到视口中间；若目标躲在我们自己的横幅底下，点击瞬间藏横幅防误点。
  async function realClick(el) {
    if (!el) return false;
    const t = el.closest("button,[role=button],a") || el;
    try { t.scrollIntoView({ block: "center", inline: "center" }); } catch (_) { /* ignore */ }
    await sleep(150);
    let x = 0, y = 0;
    try { const r = t.getBoundingClientRect(); x = r.left + r.width / 2; y = r.top + r.height / 2; } catch (_) { /* ignore */ }
    const bn = document.getElementById("__qk_rpa_banner");
    const hideBn = bn && y > 0 && y < (bn.getBoundingClientRect().bottom + 6);
    if (hideBn) bn.style.display = "none";   // 目标在横幅底下→点击期间藏横幅（真实点击走坐标命中）
    let done = false;
    try {
      if (typeof window.__QK_REAL_CLICK === "function" && x && y) {
        const r = await window.__QK_REAL_CLICK(x, y);
        if (r && r.ok) done = true;
      }
    } catch (_) { /* fall through 到合成事件 */ }
    if (!done) {
      const target = (x && y && document.elementFromPoint(x, y)) || t;
      try {
        const opt = { bubbles: true, cancelable: true, clientX: x, clientY: y, view: window };
        for (const type of ["pointerover", "pointerenter", "pointerdown", "mousedown", "pointerup", "mouseup", "click"]) {
          try { target.dispatchEvent(type.startsWith("pointer") ? new PointerEvent(type, opt) : new MouseEvent(type.replace(/^pointer(down|up)$/, "mouse$1"), opt)); } catch (_) { /* ignore */ }
        }
      } catch (_) { try { target.click(); } catch (__) { /* ignore */ } }
    }
    if (hideBn) { try { bn.style.display = ""; } catch (_) { /* ignore */ } }
    await sleep(120);
    return true;
  }

  // 把当前所有可见弹窗/抽屉/浮层的文字吐出来（建应用等弹窗改版时，看新结构用）。
  function dumpModals(tag) {
    try {
      const conts = [...document.querySelectorAll(".ud__modal__content,.ud__dialog__content,[role=dialog],.ud__drawer__content,[class*=modal],[class*=drawer],[class*=popover],[class*=dropdown]")]
        .filter(visible);
      if (!conts.length) { emit("debug", `[${tag}] 无可见弹窗/抽屉/浮层`); return; }
      conts.slice(0, 3).forEach((c, i) => emit("debug", `[${tag}] 浮层#${i}(${(c.className || "").slice(0, 40)}): ${clip(c.innerText).slice(0, 260)}`));
    } catch (_) { /* ignore */ }
  }

  // 列表页找同名应用的 appId（幂等复用·防重复创建·支持重跑）。名称精确匹配，避免误伤。
  function existingAppId(name) {
    const n = clip(name);
    if (!n) return "";
    const links = [...document.querySelectorAll('a[href*="/app/cli_"]')].filter(visible);
    for (const a of links) {
      const row = a.closest("tr,li") || a.parentElement || a;
      const txt = clip(row.innerText);
      if (clip(a.innerText) === n || (txt && txt.includes(n))) {
        const m = (a.getAttribute("href") || "").match(/\/app\/(cli_\w+)/);
        if (m) return m[1];
      }
    }
    return "";
  }

  // 只在可见弹窗/抽屉内找按钮（避免点到页面底层的同名按钮，如到处都有的「确定」）。
  function modalBtn(texts) {
    const dlgs = [...document.querySelectorAll(".ud__modal__content,.ud__dialog__content,[role=dialog],.ud__drawer__content")]
      .filter(visible);
    for (const dlg of dlgs) {
      for (const t of texts) {
        const cands = [...dlg.querySelectorAll("button,[role=button]")]
          .filter((el) => visible(el) && clip(el.innerText) === clip(t));
        if (cands.length) return cands[0];
      }
    }
    return null;
  }
  const anyModalOpen = () =>
    [...document.querySelectorAll(".ud__modal__content,.ud__dialog__content,[role=dialog],.ud__drawer__content")]
      .some(visible);

  // 权限码/事件名是否出现在页面文本里——必须整词匹配：im:message 是 im:message:send_as_bot 的
  // 前缀子串，includes 会把「只开了 send_as_bot」误判成「im:message 也开了」→ 提前放行漏权限。
  function bodyHasCode(code) {
    const esc = String(code).replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    return new RegExp(`(^|[^\\w:.])${esc}($|[^\\w:.])`).test(bodyText());
  }

  const curAppId = () => (location.href.match(/\/app\/(cli_\w+)/) || [])[1] || "";
  // 原来写死 open.feishu.cn——海外 Lark 客户跳页会跳回中国版后台。跟当前页面域名走；不在两家后台域名上（如登录页）时按面板
  // 给的 console_url 选。
  const consoleOrigin = () => {
    if (/^open\.(feishu\.cn|larksuite\.com)$/.test(location.hostname)) return location.origin;
    return /^https:\/\/open\.larksuite\.com\//.test(String(CFG().console_url || "")) ? "https://open.larksuite.com" : "https://open.feishu.cn";
  };
  const goto = (appId, page) => {
    location.hash = "";
    location.href = appId ? `${consoleOrigin()}/app/${appId}/${page}` : `${consoleOrigin()}/app`;
  };
  // 带冷却的导航（状态机驱动器每 1.5s 跑一次，别在页面加载中反复 goto）。
  let _navAt = 0;
  function nav(appId, page) {
    const now = Date.now();
    if (now - _navAt < 8000) return;
    _navAt = now;
    goto(appId, page);
  }
  // 当前是否在某应用的某页（page 可带 ?query）。
  function onPage(appId, page) {
    const [path, q] = String(page || "").split("?");
    if (appId && !location.pathname.includes(`/app/${appId}/`)) return false;
    if (path && !location.pathname.endsWith(`/${path}`)) return false;
    if (q && !location.search.includes(q)) return false;
    return true;
  }

  // ─────────────── 网页横幅（免 DevTools 也能看进度·可带操作按钮）───────────────
  let _lastBanner = "";
  function banner(text, color, actions) {
    try {
      const key = text + "|" + (actions || []).map((a) => a.label).join(",");
      let el = document.getElementById("__qk_rpa_banner");
      if (!el) {
        el = document.createElement("div");
        el.id = "__qk_rpa_banner";
        el.style.cssText = "position:fixed;top:0;left:0;right:0;z-index:2147483647;padding:14px 20px;" +
          "font:600 15px/1.5 system-ui;color:#fff;text-align:center;box-shadow:0 2px 12px rgba(0,0,0,.3);white-space:pre-wrap";
        document.body.appendChild(el);
      } else if (key === _lastBanner) {
        return; // 文案没变就别重渲染——不然用户正要点的按钮每 1.5s 被重建一次点不中
      }
      _lastBanner = key;
      el.style.background = color || "#c98940";
      el.textContent = "";
      const span = document.createElement("span");
      span.textContent = L("Lucia配置助手：", "Lucia setup assistant: ", "Pembantu konfigurasi Lucia: ") + text;
      el.appendChild(span);
      (actions || []).forEach((a) => {
        const b = document.createElement("button");
        b.textContent = a.label;
        b.style.cssText = "margin-left:12px;padding:4px 14px;border:0;border-radius:8px;" +
          "font:600 13px system-ui;cursor:pointer;background:#fff;color:#7a4a1c;vertical-align:middle";
        b.onclick = () => { try { a.fn(); } catch (_) { /* ignore */ } };
        el.appendChild(b);
      });
    } catch (_) { /* ignore */ }
  }

  // ── 后台按钮/标签词表：中文后台在前、Lark 英文后台在后（英文取自 Lark 官方英文文档与截图）──
  const W = {
    createApp: ["创建企业自建应用", "Create Custom App"],
    appType: ["企业自建应用", "自建应用", "自定义应用", "普通应用", "下一步", "Custom App", "Next"],
    createOk: ["创建", "确定", "确认", "Create", "OK", "Confirm"],
    create: ["创建", "Create"],
    botBlock: ["与用户在聊天中交互", "interact with users in a chat", "机器人", "Bot"],
    add: ["添加", "Add", "+ Add", "+Add"],
    botOk: ["启用", "确定", "确认", "添加", "Enable", "OK", "Confirm", "Add"],
    authReady: ["开通权限", "批量处理", "批量开通", "Add in bulk", "API Scopes", "Manage scopes"],
    grantOpen: ["开通权限", "Add permission scopes to app", "Enable Scopes", "Add Scopes", "Apply for scopes"],
    addEvents: ["添加事件", "Add Events", "Add Event"],
    tabEvent: ["事件配置", "Event Configuration"],
    tabCallback: ["回调配置", "Callback Configuration"],
    tabSafe: ["加密策略", "Encryption Strategy"],
    opener: ["配置订阅方式", "编辑请求地址", "编辑", "配置", "Edit", "Configure"],
    subLabel: ["订阅方式", "回调方式", "Subscription mode", "Callback mode", "Callback subscription mode"],
    save: ["保存", "Save"],
    cancel: ["取消", "Cancel"],
    createVer: ["创建版本", "新建版本", "Create a version", "Create Version", "Create version"],
    verNo: ["版本号", "App version"],
    verNote: ["更新说明", "Update notes"],
    allStaff: ["全体员工", "All members", "All employees"],
    apply: ["申请线上发布", "申请发布", "提交审核", "Submit for release", "Submit for Release", "Apply for release", "Submit for review"],
    applyOk: ["确认发布", "申请发布", "确定", "确认", "提交", "Submit for release", "Confirm", "OK", "Submit", "Publish", "Release"],
  };
  const TO_SERVER = /发送至开发者服务器|developer'?s server|developer server/i;
  const NOT_FIELD = /搜索|文档|Log|错误|Search|document|error/i;

  // ──────────────────────── 步骤 1：建应用（已验通）────────────────────────
  // opts.submit=false → 只填名称/描述，停手不点「创建」（联调安全模式）。
  // opts.submit=true  → 填完点「创建」，等页面跳到新应用，返回新 App ID。
  async function createApp(cfg, opts = {}) {
    const submit = opts.submit === true;
    emit("step", `建应用：${cfg.name}`);

    let createBtn = clickableByText(W.createApp);
    if (!createBtn) {
      goto("", "");
      createBtn = await waitText(W.createApp, { timeout: 12000 });
    }
    await realClick(createBtn);    // 真实鼠标事件（飞书部分按钮不吃合成 click）
    await sleep(1200);

    // ⚠️ 飞书 2026-07 改版：建应用入口的弹窗结构变了（顶部多了「智能体应用」推广），旧靠"应用名称"
    //    四个字定位的方式已碎。改**结构化定位**：任一可见弹窗/抽屉里、placeholder 不是搜索/App ID/文档
    //    的第一个文本框 = 应用名称框（名称框常是无 type 属性的 <input>，用 getAttribute('type')===null 兜住）。
    const findName = () => {
      const conts = [...document.querySelectorAll(".ud__modal__content,.ud__dialog__content,[role=dialog],.ud__drawer__content")].filter(visible);
      for (const dlg of conts) {
        const nameEl = [...dlg.querySelectorAll("input")].find((el) =>
          visible(el) && !el.readOnly && (el.type === "text" || el.getAttribute("type") === null) &&
          !/搜索|Log|文档|App\s*ID|Search/i.test(el.placeholder || ""));
        if (nameEl) return { dlg, nameEl };
      }
      return null;
    };
    // 若先弹「选择应用类型」二选一（智能体应用 / 企业自建应用）→ 先点「企业自建/自建/普通」进入填写步。
    const pickTypeIfAny = async () => {
      if (findName()) return false;
      for (const label of W.appType) {
        const b = modalBtn([label]);
        if (b) { await realClick(b); return true; }
      }
      return false;
    };

    let found = null;
    const t0 = Date.now();
    while (Date.now() - t0 < 15000) {
      found = findName();
      if (found) break;
      await pickTypeIfAny();
      await sleep(500);
    }
    if (!found) {
      snapshot("create-dialog-miss");
      dumpModals("create-dialog-miss");
      const cb = clickableByText(W.createApp);
      emit("debug", `[create-btn] ${cb ? (cb.tagName + "." + (cb.className || "").slice(0, 40) + " disabled=" + !!cb.disabled) : "未找到按钮"}`);
      if (cb) { await realClick(cb); await sleep(1600); found = findName(); }  // 再点一次兜底
    }
    if (!found) throw new Error("创建应用对话框（没找到名称输入框，已吐弹窗快照到 Console）");

    fillReact(found.nameEl, (cfg.name || "").slice(0, 32));
    const descEl = found.dlg.querySelector("textarea");
    if (descEl) fillReact(descEl, (cfg.desc || "").slice(0, 120));
    emit("ok", "名称/描述已填");

    if (opts.presetIcon) {
      const icon = found.dlg.querySelector('[class*=icon-item],[class*=preset] img, [class*=avatar] [class*=item]');
      if (icon) { await realClick(icon.closest("[role=button],button,li,div") || icon); emit("ok", "已选预设图标"); }
    }

    if (!submit) {
      emit("pause", "安全模式：已填好，未提交。请核对后手动点「创建」或「取消」");
      return { ok: true, submitted: false };
    }

    const before = curAppId();
    await realClick(modalBtn(W.createOk) || clickableByText(W.create));
    const appId = await waitFor(() => {
      const id = curAppId();
      return id && id !== before ? id : null;
    }, { what: "新应用创建后跳转", timeout: 20000 });
    emit("ok", `应用已创建：${appId}`);
    return { ok: true, submitted: true, appId };
  }

  // ──────────────────────── 步骤 2：启用机器人 ────────────────────────
  // /capability（添加应用能力）页：机器人卡片那一行点「添加」；点完可能弹确认框（启用/确定）→ 跟着点。
  async function enableBot(appId) {
    appId = appId || curAppId();
    if (!appId) throw new Error("enableBot：拿不到 App ID（不在应用页内）");
    if (!onPage(appId, "capability")) {
      goto(appId, "capability");
      await waitFor(() => /机器人|\bBot\b/.test(bodyText()), { what: "能力页-机器人卡片", timeout: 15000 });
    }
    emit("step", "启用机器人能力");

    // 已启用则没有「添加」按钮（或显示「已添加」）→ 幂等：找不到添加就当已启用。
    const addBtn = buttonInBlockWith(W.botBlock.slice(0, 2), W.add)
      || buttonInBlockWith(W.botBlock.slice(2), W.add);
    if (!addBtn) {
      emit("ok", "机器人已启用（无「添加」按钮），跳过");
      return { ok: true, already: true };
    }
    await realClick(addBtn);
    await sleep(900);
    // 有的版本点「添加」会弹确认框——只在可见弹窗内找确认按钮，绝不点页面底层同名按钮。
    const confirm = modalBtn(W.botOk);
    if (confirm) { await realClick(confirm); await sleep(800); }
    emit("ok", "已启用机器人能力");
    return { ok: true, already: false };
  }

  // ──────────────────────── 步骤 3：开通权限（半自动·已验通）────────────────────────
  // 【最终方案·定】飞书对权限开通系统性防自动化（Monaco/搜索框/懒加载三重墙）→ 半自动：引擎自动开面板 + 权限码写剪贴板 +
  // 横幅引导客户真实 Ctrl+V 粘贴勾选（飞书搜索框对真实粘贴响应过滤——已验通「已选(8)」）。
  async function importPermissions(appId, permissionJson, opts = {}) {
    appId = appId || curAppId();
    if (!onPage(appId, "auth")) {
      goto(appId, "auth");
      await waitText(W.authReady, { timeout: 12000 });
    }
    const scopes = Array.isArray(permissionJson) ? permissionJson
      : (permissionJson && permissionJson.scopes && permissionJson.scopes.tenant) ? permissionJson.scopes.tenant
      : (() => { try { const o = JSON.parse(permissionJson); return (o.scopes && o.scopes.tenant) || []; } catch (_) { return []; } })();
    emit("step", `半自动开通 ${scopes.length} 个权限`);
    return await grantScopesSemiAuto(scopes, opts);
  }

  // 半自动两步的引导文字（按界面语言；引用的按钮名按后台语言）
  function permsText(scopes, copied, panelOpen) {
    const zhC = consoleZh();
    return L(
      (zhC ? (panelOpen ? "已打开「开通权限」面板。" : "请点「开通权限」打开面板。") : "") +
        `已把 ${scopes.length} 个权限${copied ? "复制到剪贴板" : ""}：在${zhC ? "面板顶部" : "权限页"}搜索框里逐个粘贴权限码→勾选→最后点${zhC ? "「确认开通权限」" : "“Add in bulk”（再点 “Confirm”）"}。\n权限码：` + scopes.join("  "),
      (zhC ? (panelOpen ? "The 「开通权限」 panel is open. " : "Click 「开通权限」 to open the panel. ") : "") +
        `${copied ? "Copied" : "Prepared"} ${scopes.length} scopes${copied ? " to the clipboard" : ""}: paste each scope code into the search box (Ctrl+V) → tick it → when all are ticked click ${zhC ? "「确认开通权限」" : "“Add in bulk” (then “Confirm”)"}.\nScopes: ` + scopes.join("  "),
      (zhC ? (panelOpen ? "Panel 「开通权限」 sudah dibuka. " : "Klik 「开通权限」 untuk membuka panel. ") : "") +
        `${scopes.length} skop ${copied ? "telah disalin ke papan klip" : "disediakan"}: tampal setiap kod skop dalam kotak carian (Ctrl+V) → tandakan → setelah semua ditanda klik ${zhC ? "「确认开通权限」" : "“Add in bulk” (kemudian “Confirm”)"}.\nSkop: ` + scopes.join("  "));
  }
  function eventsText(names, copied) {
    return L(
      `已打开${CL("添加事件", "Add Events")}。已把 ${names.length} 个事件名${copied ? "复制到剪贴板" : ""}：在搜索框粘贴（Ctrl+V）→勾选→点${CL("添加", "Confirm")}。\n事件：` + names.join("  "),
      `Opened ${CL("添加事件", "Add Events")}. ${copied ? "Copied" : "Prepared"} ${names.length} event names${copied ? " to the clipboard" : ""}: paste into the search box (Ctrl+V) → tick → click ${CL("添加", "Confirm")}.\nEvents: ` + names.join("  "),
      `${CL("添加事件", "Add Events")} dibuka. ${names.length} nama acara ${copied ? "telah disalin ke papan klip" : "disediakan"}: tampal dalam kotak carian (Ctrl+V) → tandakan → klik ${CL("添加", "Confirm")}.\nAcara: ` + names.join("  "));
  }
  const verNote = () => L("接入Lucia AI 中控：启用消息机器人、多维表格与日历能力。",
    "Connect Lucia AI Hub: enable the messaging bot, Base and Calendar.", "Sambungan Lucia AI Hub: dayakan bot mesej, Base dan Kalendar.");

  // 「开通权限」面板是否开着（开着时面板里本身列着权限码，不能拿页面有码当已开通）。
  // 英文后台的面板/列表结构没实测过——认到「Add in bulk / Confirm」就按「开着」算：宁可等人点「已完成，继续」，不误判放行。
  const grantPanelOpen = () => [...document.querySelectorAll("div,section")]
    .some((el) => visible(el) && /tenant_access_token/.test(el.innerText || "") && /确认开通权限|Add in bulk|Confirm/.test(el.innerText || ""));

  async function grantScopesSemiAuto(scopes, opts = {}) {
    if (!grantPanelOpen()) {
      const gb = [...document.querySelectorAll("button")].find((el) => visible(el) && W.grantOpen.includes(clip(el.innerText)));
      if (gb) { gb.click(); const t0 = Date.now(); while (Date.now() - t0 < 6000 && !grantPanelOpen()) await sleep(200); }
    }
    const list = scopes.join("\n");
    let copied = false;
    try { await navigator.clipboard.writeText(list); copied = true; } catch (_) { copied = false; }
    if (!opts.quiet) {
      banner(permsText(scopes, copied, grantPanelOpen()), "#c98940");
    }
    emit("ok", `半自动引导：面板已开(${grantPanelOpen()})，权限码已复制(${copied})`);
    return { ok: true, mode: "semi-auto", scopes, panelOpen: grantPanelOpen(), copied };
  }

  // ──────────────────────── 步骤 4：添加事件（半自动·同权限）────────────────────────
  async function addEvents(appId, events, opts = {}) {
    appId = appId || curAppId();
    if (!onPage(appId, "event") || /tab=/.test(location.search)) {
      goto(appId, "event");
      await waitText(W.addEvents, { timeout: 12000 });
    }
    const names = (events || []).map((e) => e.event || e);
    emit("step", `半自动添加 ${names.length} 个事件`);
    const addBtn = clickableByText(W.addEvents);
    if (addBtn) { await realClick(addBtn); await sleep(800); }
    let copied = false;
    try { await navigator.clipboard.writeText(names.join("\n")); copied = true; } catch (_) { copied = false; }
    if (!opts.quiet) {
      banner(eventsText(names, copied), "#c98940");
    }
    emit("ok", `半自动引导：事件名已复制(${copied})`);
    return { ok: true, mode: "semi-auto", events: names, copied };
  }

  // 单个 tab 的订阅方式配置（8.4·按试跑快照的真实内联表单结构写）。
  async function configureSubscribe(tabName, url, opts = {}) {
    if (!url) return false;   // 空地址绝不往表单里塞
    const tab = clickableByText(tabName);
    if (Array.isArray(tabName)) tabName = tab ? clip(tab.innerText) : tabName[0];
    if (tab) { await realClick(tab); await sleep(900); }
    // 表单已展开的判定：出现可见 radio，或同屏有「保存」+「取消」按钮（内联表单·非弹窗）。
    const formOpen = () =>
      [...document.querySelectorAll("input[type=radio]")].some(visible)
      || (!!clickableByText(W.save) && !!clickableByText(W.cancel));
    // ① 展开编辑表单：文字按钮（旧版）→「订阅方式/回调方式」标签旁的无字图标（铅笔·新版真身）。
    if (!formOpen()) {
      for (const opener of W.opener) {
        const ob = clickableByText(opener);
        if (ob) { await realClick(ob); await sleep(700); if (formOpen()) break; }
      }
    }
    if (!formOpen()) {
      const lab = elsByText(W.subLabel, { exact: true, sel: "div,span,p,h3,h4" })[0];
      let node = lab;
      for (let i = 0; i < 4 && node && !formOpen(); i++) {
        node = node.parentElement;
        if (!node) break;
        const icons = [...node.querySelectorAll("button,[role=button],svg,[class*=icon]")]
          .filter((el) => visible(el) && clip(el.innerText) === "").slice(0, 3);
        for (const ic of icons) {
          await realClick(ic.closest("button,[role=button]") || ic);
          await sleep(700);
          if (formOpen()) break;
        }
      }
    }
    if (!formOpen()) { snapshot(`webhook-${tabName}`); return false; }
    // ② 选「将事件/回调发送至开发者服务器」——先点文字标签（点标签=选中单选），radio 逐个反查兜底。
    let picked = false;
    const lbl = [...document.querySelectorAll("label,span,div,p")]
      .filter((el) => visible(el) && !(el.closest && el.closest("#__qk_rpa_banner")) && TO_SERVER.test(clip(el.innerText)))
      .sort((a, b) => clip(a.innerText).length - clip(b.innerText).length)[0];
    if (lbl) { await realClick(lbl); picked = true; }
    if (!picked) {
      for (const r of [...document.querySelectorAll("input[type=radio]")].filter(visible)) {
        let n = r.parentElement;
        for (let i = 0; i < 5 && n; i++) {
          const t = clip(n.innerText);
          if (t.length > 80) break;                       // 越过本行进了整个表单容器就停
          if (TO_SERVER.test(t)) { await realClick(r); picked = true; break; }
          n = n.parentElement;
        }
        if (picked) break;
      }
    }
    await sleep(700);
    // ③ URL 输入框（选完 radio 才渲染）：可见、可编辑、非顶部文档搜索框。
    const urlEl = await waitFor(() => [...document.querySelectorAll("input")].find((el) =>
      visible(el) && !el.readOnly && (el.type === "text" || el.type === "url") &&
      !NOT_FIELD.test(el.placeholder || "")), { what: "回调地址输入框", timeout: 6000 })
      .catch(() => null);
    if (!urlEl) { snapshot(`webhook-url-${tabName}`); return false; }
    fillReact(urlEl, url);
    await sleep(300);
    if (urlEl.value !== url) {   // React setter 被拦 → 真实焦点 + 主进程逐字键入
      await realClick(urlEl);
      await sleep(200);
      try { if (typeof window.__QK_REAL_TYPE === "function") await window.__QK_REAL_TYPE(url); } catch (_) { /* ignore */ }
    }
    // ④ 保存（表单里还有「验证」按钮可选，不点——保存本身就会向服务器发 challenge 验证）。
    const save = clickableByText(W.save);
    if (save && opts.commit !== false) { await realClick(save); await sleep(1500); }
    emit("ok", `${tabName}：已选发送至开发者服务器并填好地址${save ? "、已保存" : ""}`);
    return true;
  }

  // ──────────────────────── 步骤 5：填回调地址（尽力自动·横幅兜底）────────────────────────
  // 事件页两处可能要填：①「事件配置」订阅方式（将事件发送至开发者服务器→请求地址）②「回调配置」tab。
  // ⚠️ 保存时飞书会向该地址发 challenge 验证——后端必须在线且已配好该应用的验签 Token，否则飞书拒绝保存。
  //    所以全链顺序是先读凭证/Token 回填后端、再来填回调（credsSaveWait 在前）。
  async function setWebhook(appId, url, opts = {}) {
    appId = appId || curAppId();
    if (!onPage(appId, "event")) {
      goto(appId, "event");
      await waitText(W.addEvents, { timeout: 12000 });
    }
    emit("step", "填回调地址");
    let copied = false;
    try { await navigator.clipboard.writeText(url); copied = true; } catch (_) { /* ignore */ }

    // 8.4（试跑两轮快照拼出的真实结构）：订阅方式=「未配置」+铅笔图标 → 点铅笔后是
    // **页面内展开的编辑表单**（不是弹窗！有 验证/保存/取消 按钮 + 两个 radio 单选）→
    // 必须先选中「将事件发送至开发者服务器」radio，**URL 输入框才会出现** → 填地址 → 保存。
    // 事件配置/回调配置两个 tab 各配一遍。8.3 的错：拿 anyModalOpen 当"打开了"的判定（表单
    // 是内联的判不到）+ 没选 radio 就找 URL 框（框还没渲染）。
    let filledAny = false;
    for (const tabName of [W.tabEvent, W.tabCallback]) {
      const ok = await configureSubscribe(tabName, url, opts);
      if (ok) filledAny = true;
    }
    // 收尾切回「事件配置」tab——后续 webhookWait 在这个 tab 上核对保存结果。
    const backTab = clickableByText(W.tabEvent);
    if (backTab) { await realClick(backTab); await sleep(600); }
    if (!filledAny && !opts.quiet) {
      banner(L(`没找到回调地址输入框——请手动：${CL("事件配置", "Event Configuration")}里选${CL("将事件发送至开发者服务器", "Send notifications to developer's server")}，粘贴地址（已复制${copied ? "✓" : "，复制按钮在Lucia面板"}）并${CL("保存", "Save")}。`,
        `Couldn't find the callback address box — please do it manually: in ${CL("事件配置", "Event Configuration")} choose ${CL("将事件发送至开发者服务器", "Send notifications to developer's server")}, paste the address (${copied ? "already copied ✓" : "the copy button is in the Lucia panel"}) and click ${CL("保存", "Save")}.`,
        `Kotak alamat panggil balik tidak ditemui — sila buat secara manual: dalam ${CL("事件配置", "Event Configuration")} pilih ${CL("将事件发送至开发者服务器", "Send notifications to developer's server")}, tampal alamat (${copied ? "sudah disalin ✓" : "butang salin ada di panel Lucia"}) dan klik ${CL("保存", "Save")}.`), "#b03a3a");
    }
    emit(filledAny ? "ok" : "warn", filledAny ? "回调地址已尝试填写+保存" : "未找到回调地址框（已横幅引导手动）");
    return { ok: filledAny, copied };
  }

  // 掩码字段揭示后读值（加密策略页截图真结构）：Verification Token / App Secret都显示成一排星号 + 一排无字图标，但**两行
  // 图标顺序不同**：Verification Token 行 =【👁眼睛 · 🔄重置 · ✏️编辑】→ 只允许点第 1 个；App Secret 行 =【📋复制 · 👁眼睛
  // · 🔄重置】→ 允许点前 2 个（复制无害，眼睛揭示）。安全铁律：maxClicks 按行收紧，**永不点到重置**——真应用上误点重置会作
  // 废线上凭证。
  //    8.4 及之前"连点最多 3 个图标"的写法就是这颗雷，已拆。另加保险：点完若弹出含「重置」字样的
  //    确认框，立即点「取消」并停手转人工。
  async function revealAndRead(labelText, maxClicks, excludeLabel) {
    const readIt = () => {
      const v = valueNearLabel(labelText);
      return v && !/^cli_/.test(v) && !/^\*+$/.test(v) ? v : "";
    };
    let v = readIt();
    if (v) { emit("debug", `[reveal:${labelText}] 明文直读成功（${v.length}位）`); return v; }
    // 8.6 修根因：老写法拿"innerText 含标签的最短 div"当行容器——那常常只框住标签文字本身，
    // 里面根本没图标 → 眼睛从没被点过、静默返回空（v8.5 试跑 verify_token 仍空的头号嫌疑）。
    // 改成：锚定标签本体 → **逐级上浮**找到第一个含图标的容器；上浮途中一旦碰到其它字段的标签
    // （excludeLabel）立即停手——绝不摸到隔壁行的重置钮（Encrypt Key 行第一个图标就是重置）。
    const lab = elsByText(labelText, { exact: false, sel: "div,span,p,label" })
      .sort((a, b) => clip(a.innerText).length - clip(b.innerText).length)[0];
    if (!lab) { emit("debug", `[reveal:${labelText}] 没找到标签节点`); return ""; }
    const pickIcons = (root) => [...root.querySelectorAll("button,[role=button],svg,[class*=icon]")]
      .filter((el) => visible(el))
      .filter((el) => !(el.closest && el.closest('[class*="label"]')))   // 8.7:标签列的「?」帮助图标不算(Secret 实测点了个寂寞)
      .filter((el) => {
        const t = clip(el.innerText) + ((el.getAttribute && ((el.getAttribute("title") || "") + (el.getAttribute("aria-label") || ""))) || "");
        if (/重置|删除|编辑|reset|delete|edit/i.test(t)) return false;
        return clip(el.innerText) === "" || clip(el.innerText) === "查看" || clip(el.innerText) === "View";
      });
    // 8.7:行容器必须**图标和掩码星号同在**——只含图标不含星号=停在了标签列/别的块。
    // （App Secret 实测卡这:标签列有个「?」帮助图标,老条件就地停了,永远走不到右边真正的值列。）
    let row = lab, icons = [];
    for (let i = 0; i < 5 && row; i++) {
      icons = pickIcons(row);
      if (icons.length && /\*{4,}/.test(row.innerText || "")) break;
      icons = [];
      const next = row.parentElement;
      if (!next) break;
      if (excludeLabel && (next.innerText || "").includes(excludeLabel)) {
        emit("debug", `[reveal:${labelText}] 上浮第${i}层碰到「${excludeLabel}」标签，停（防点隔壁行）`);
        break;
      }
      row = next;
    }
    if (!icons.length) { emit("debug", `[reveal:${labelText}] 没找到「图标+掩码星号」同在的行容器（防呆停手）`); return ""; }
    emit("debug", `[reveal:${labelText}] 行=${row.tagName}.${String(row.className || "").slice(0, 30)} 图标数=${icons.length} 允许点前${Math.max(1, maxClicks || 1)}个`);
    for (const ic of icons.slice(0, Math.max(1, maxClicks || 1))) {
      await realClick(ic.closest("button,[role=button]") || ic);
      await sleep(800);
      // 保险：若误触弹出「重置」类确认框 → 立即取消并停手（宁可人工，不碰重置）。
      const dlgs = [...document.querySelectorAll(".ud__modal__content,.ud__dialog__content,[role=dialog]")].filter(visible);
      const danger = dlgs.find((d) => /重置|确定要|reset|are you sure/i.test(d.innerText || ""));
      if (danger) {
        const cancel = modalBtn(W.cancel);
        if (cancel) await realClick(cancel);
        emit("warn", `${labelText}：误触到确认弹窗已取消，转人工揭示`);
        return "";
      }
      v = readIt();
      emit("debug", `[reveal:${labelText}] 点 1 个图标后读到 ${v ? v.length + "位" : "空"}`);
      if (v) return v;
    }
    await sleep(1000);
    v = readIt();    // 揭示有动画/请求延迟，最后再读一拍
    emit("debug", `[reveal:${labelText}] 最终读到 ${v ? v.length + "位" : "空"}`);
    return v;
  }

  // ──────────────────────── 步骤 6：读验签 Token ────────────────────────
  // /event?tab=safe（加密策略）→ Verification Token 是**掩码字段**（8.4 试跑读空的根因）→
  // 点眼睛揭示后按标签就近读。Encrypt Key 常显示「未开启」＝合法为空。
  async function readVerifyToken(appId) {
    appId = appId || curAppId();
    if (!/Verification Token/i.test(bodyText())) {
      if (!onPage(appId, "event")) goto(appId, "event?tab=safe");
      try {
        await waitFor(() => /Verification Token/i.test(bodyText()), { what: "加密策略页", timeout: 6000 });
      } catch (_) {
        const tab = clickableByText(W.tabSafe);
        if (tab) { await realClick(tab); }
        await waitFor(() => /Verification Token/i.test(bodyText()), { what: "加密策略tab", timeout: 9000 });
      }
    }
    await sleep(600);
    emit("step", "读 Verification Token");
    // 8.7 顺序有讲究：**先读 Encrypt Key、后揭示 VT**——EK 未开启时它的就近读值会上浮到包含
    // 两字段的大容器,若 VT 已被揭示成明文就会被误抓给 EK(实测 encrypt_key===verify_token 串值)。
    // VT 还是星号时读 EK,正则抓不到星号=正确为空。再加保险:读完若两值相同,EK 置空。
    let encryptKey = valueNearLabel("Encrypt Key");     // EK 行第1个图标是重置——只读不点(未开启=合法为空)
    const token = await revealAndRead("Verification Token", 1, "Encrypt Key");
    if (encryptKey && encryptKey === token) encryptKey = "";
    if (!token) {
      snapshot("verify-token");
      banner(L("验签 Token 自动揭示失败：请点 Verification Token 旁的眼睛图标显示后复制，粘到Lucia面板该应用的「验证 Token」框。",
        "Couldn't reveal the Verification Token automatically: click the eye icon next to Verification Token, copy it, and paste it into this app's “Verification Token” box in the Lucia panel.",
        "Verification Token tidak dapat didedahkan secara automatik: klik ikon mata di sebelah Verification Token, salin, dan tampal ke kotak “Verification Token” aplikasi ini di panel Lucia."), "#b03a3a");
    }
    emit(token ? "ok" : "warn", token ? `已读到验签 Token（${token.slice(0, 6)}…共${token.length}位）` : "未读到验签 Token（已横幅引导手动·绝不自动点重置）");
    return { ok: !!token, token, encryptKey };
  }

  // ──────────────────────── 步骤 7：读凭证 App ID / App Secret ────────────────────────
  // /baseinfo：App ID 从 URL 抓；App Secret 常被掩码——先试点开「查看」类揭示钮（只点图标钮/白名单文字，
  // **绝不点带「重置/删除」字样的**——重置会作废旧 Secret），再按标签就近读值。读不到=横幅引导手动复制。
  async function readCredentials(appId) {
    appId = appId || curAppId();
    if (!onPage(appId, "baseinfo")) {
      goto(appId, "baseinfo");
      await waitFor(() => /App Secret/i.test(bodyText()), { what: "凭证与基础信息页", timeout: 15000 });
    }
    await sleep(600);
    emit("step", "读凭证 App ID / App Secret");
    const id = curAppId() || appId;

    // 8.5：掩码揭示统一走 revealAndRead——**只点行里第一个图标(眼睛)**,绝不连点(第2个是重置=拆雷)。
    // App Secret 行的图标序是【📋复制·👁眼睛·🔄重置】,revealAndRead 点的第一个是复制(无害),
    // 读不出再由人工兜底——宁可手动,不冒险碰重置。
    let secret = await revealAndRead("App Secret", 2, "App ID");
    if (!secret) {
      snapshot("baseinfo-secret");
      banner(L("App Secret 自动读取失败（飞书可能要求安全验证）：请点 App Secret 旁的「复制」，回Lucia面板粘到该应用的 App Secret 框（面板始终保留手动填写）。",
        "Couldn't read the App Secret automatically (the console may require a security check): click “Copy” next to App Secret and paste it into this app's App Secret box in the Lucia panel (manual entry is always available there).",
        "App Secret tidak dapat dibaca secara automatik (konsol mungkin memerlukan semakan keselamatan): klik “Copy” di sebelah App Secret dan tampal ke kotak App Secret aplikasi ini di panel Lucia (isian manual sentiasa tersedia)."), "#b03a3a");
    }
    emit(secret ? "ok" : "warn", secret ? "已读到 App ID + App Secret" : "App Secret 需手动复制（已横幅引导）");
    return { ok: !!secret, appId: id, appSecret: secret };
  }

  // ──────────────────────── 步骤 8：创建版本 + 申请发布（新增）────────────────────────
  // /version（版本管理与发布）→「创建版本」→ 填版本号/更新说明（可用范围尽量选全体员工）→「保存」
  // →「申请线上发布」→ 弹窗确认。⚠️ 自建应用发布要**企业管理员审核**（通常就是老板自己：飞书客户端
  // 「工作台-审批」或 admin.feishu.cn 通过）——引擎提交申请后横幅说清楚，不吹「已发布」。
  async function publishVersion(appId, opts = {}) {
    appId = appId || curAppId();
    if (!appId) throw new Error("publishVersion：拿不到 App ID");
    if (!onPage(appId, "version")) {
      goto(appId, "version");
      await waitFor(() => clickableByText(W.createVer) || /版本管理|Version Management/.test(bodyText()), { what: "版本管理页", timeout: 15000 });
    }
    emit("step", "创建版本并申请发布");

    const ver = opts.version || "1.0.0";
    const note = opts.note || verNote();

    // ① 点「创建版本」（可能整页跳到 version/create——状态机会在新页面续跑 publishForm）
    const createBtn = clickableByText(W.createVer);
    if (createBtn) { await realClick(createBtn); await sleep(1200); }

    // ② 填版本表单（同页弹窗或新页面都按标签就近找）
    const filled = await fillVersionForm(ver, note);
    if (!filled.verOk) {
      snapshot("version-form");
      dumpModals("version-form");
      banner(L(`没找到版本表单——请手动：点${CL("创建版本", "Create a version")}，${CL("版本号", "App version")}填 ${ver}，${CL("更新说明", "Update notes")}填「${note}」，${CL("保存", "Save")}后点${CL("申请线上发布", "Submit for release")}。`,
        `Couldn't find the version form — please do it manually: click ${CL("创建版本", "Create a version")}, enter ${ver} as ${CL("版本号", "App version")} and “${note}” as ${CL("更新说明", "Update notes")}, click ${CL("保存", "Save")}, then ${CL("申请线上发布", "Submit for release")}.`,
        `Borang versi tidak ditemui — sila buat secara manual: klik ${CL("创建版本", "Create a version")}, isi ${ver} sebagai ${CL("版本号", "App version")} dan “${note}” sebagai ${CL("更新说明", "Update notes")}, klik ${CL("保存", "Save")}, kemudian ${CL("申请线上发布", "Submit for release")}.`), "#b03a3a");
      return { ok: false, mode: "manual" };
    }

    // ③ 保存 + 申请发布 + 弹窗确认（每一跳找不到就交给人，绝不闷头点错）
    const save = modalBtn(W.save) || clickableByText(W.save);
    if (save) { await realClick(save); await sleep(1500); }
    const apply = clickableByText(W.apply);
    if (apply) { await realClick(apply); await sleep(900); }
    const confirm = modalBtn(W.applyOk);
    if (confirm) { await realClick(confirm); await sleep(900); }

    banner(L("版本已创建并提交发布（若飞书还有校验项请按页面提示补全）。免审核的租户提交即上线；需审核的由企业管理员（通常就是您）在飞书「工作台-审批」通过后生效。",
      "The version has been created and submitted for release (if the console asks for anything else, follow the prompts on the page). Organizations without review go live right away; otherwise it takes effect once the organization admin (usually you) approves it in Lark.",
      "Versi telah dicipta dan dihantar untuk penerbitan (jika konsol meminta perkara lain, ikut arahan di halaman). Organisasi tanpa semakan terus aktif; jika tidak, ia berkuat kuasa selepas pentadbir organisasi (biasanya anda) meluluskannya dalam Lark."), "#3a7d44");
    emit("ok", "版本创建+发布申请已提交（待企业管理员审核）");
    return { ok: true, version: ver };
  }

  async function fillVersionForm(ver, note) {
    // 版本号：标签「版本号」就近 input；或 placeholder 像 1.0.0 的。
    const verEl = fieldNearLabel(W.verNo, "input")
      || [...document.querySelectorAll("input")].find((el) => visible(el) && !el.readOnly && /\d+\.\d+\.\d+/.test(el.placeholder || ""));
    if (verEl) fillReact(verEl, ver);
    // 更新说明：标签就近 textarea；或页面第一个可见 textarea。
    const noteEl = fieldNearLabel(W.verNote, "textarea")
      || [...document.querySelectorAll("textarea")].find(visible);
    if (noteEl) fillReact(noteEl, note);
    // 可用范围：能看到「全体员工」选项就点上（新应用默认常是仅自己可用——发布给全员才能当同事用）。
    const scopeAll = clickableByText(W.allStaff);
    if (scopeAll) { await realClick(scopeAll); await sleep(300); const ok = modalBtn(["确定", "确认", "保存", "OK", "Confirm", "Save"]); if (ok) await realClick(ok); }
    return { verOk: !!verEl, noteOk: !!noteEl };
  }

  // ═══════════════════════ 全链自动跑（状态机·跨页续跑）═══════════════════════
  // 铁律⑤：控制台跳页=整页重载=引擎重载 → 进度存 sessionStorage，驱动器每 1.5s 按当前步骤续跑。
  // 步骤链（顺序有讲究：先读凭证回填后端、后填回调——飞书保存回调要 challenge 验签，后端得先有 Token）：
  //   create → bot → perms → permsWait(等人粘贴勾选) → verify(读Token) → creds(读ID/Secret→回传面板)
  //   → credsSaveWait(等人在面板点「校验并保存」) → webhook → webhookWait → events → eventsWait
  //   → publish → publishWait → 下一个应用…全部完成清状态。
  const AUTO_KEY = "__qk_auto", DONE_KEY = "__qk_auto_done";
  const S = () => { try { return JSON.parse(sessionStorage.getItem(AUTO_KEY) || "null"); } catch (_) { return null; } };
  const setS = (v) => { try { v ? sessionStorage.setItem(AUTO_KEY, JSON.stringify(v)) : sessionStorage.removeItem(AUTO_KEY); } catch (_) { /* ignore */ } };

  function startAll(apps, opts = {}) {
    if (!Array.isArray(apps) || !apps.length) { banner(L("没有待配置的应用", "No apps to configure", "Tiada aplikasi untuk dikonfigurasi"), "#b03a3a"); return; }
    try { sessionStorage.removeItem(DONE_KEY); } catch (_) { /* ignore */ }
    setS({ apps, i: 0, step: "create", appId: "", flags: {}, testMode: opts.testMode === true });
    emit("step", `全链自动配置开始：共 ${apps.length} 个应用`);
    emit("debug", `回调地址=${(apps[0] && apps[0].webhook_url) || "(空!——检查Lucia面板顶部「统一事件回调地址」)"}`);
    banner(L(`开始自动配置 ${apps.length} 个应用：${apps.map((a) => a.name).join("、")}。需要您动手的步骤会有横幅提示。`,
      `Starting auto-configuration of ${apps.length} apps: ${apps.map((a) => a.name).join(", ")}. A banner will tell you whenever a step needs you.`,
      `Memulakan konfigurasi automatik ${apps.length} aplikasi: ${apps.map((a) => a.name).join(", ")}. Sepanduk akan memberitahu anda apabila sesuatu langkah memerlukan anda.`), "#3a7d44");
  }

  function startTest() {
    const cfg = window.__QK_FEISHU_CFG || {};
    const base = (cfg.apps && cfg.apps[0]) || {};
    startAll([{
      role: "test",
      name: L("ZZLucia全链试跑-验完删", "ZZ Lucia test run - delete after", "ZZ Lucia ujian - padam selepas"),
      desc: L("Lucia配置助手全链验证用，验完即删", "Used by the Lucia setup assistant to test the full flow; delete afterwards", "Digunakan oleh pembantu konfigurasi Lucia untuk menguji aliran penuh; padam selepas itu"),
      scopes: base.scopes || ["im:message", "im:message:send_as_bot", "im:resource", "im:chat", "bitable:app", "docx:document", "drive:drive", "calendar:calendar"],
      events: base.events || [{ event: "im.message.receive_v1" }],
      webhook_url: base.webhook_url || cfg.webhook || "",
    }], { testMode: true });
  }

  function stopAll() {
    setS(null);
    try { sessionStorage.setItem(DONE_KEY, "1"); } catch (_) { /* ignore */ }
    banner(L("已停止自动配置。可在Lucia面板重新发起，或手动继续。", "Auto-configuration stopped. You can restart it from the Lucia panel or continue manually.",
      "Konfigurasi automatik dihentikan. Anda boleh memulakannya semula dari panel Lucia atau teruskan secara manual."), "#7a4a1c");
    emit("warn", "全链自动配置已被停止");
  }

  function _advance(st, step) { st.step = step; setS(st); _lastBanner = ""; }
  function _nextApp(st) {
    st.i += 1;
    if (st.i >= st.apps.length) {
      setS(null);
      try { sessionStorage.setItem(DONE_KEY, "1"); } catch (_) { /* ignore */ }
      banner(L("全部应用配置完成 ✓ 回到Lucia面板确认各应用「已接入」徽标；提交的发布申请请在飞书审批里通过。",
        "All apps configured ✓ Go back to the Lucia panel and check each app shows “Connected”; approve the submitted release requests in Lark if review is required.",
        "Semua aplikasi telah dikonfigurasi ✓ Kembali ke panel Lucia dan semak setiap aplikasi menunjukkan “Disambungkan”; luluskan permohonan penerbitan dalam Lark jika semakan diperlukan."), "#3a7d44");
      emit("ok", "全链自动配置完成");
      return;
    }
    st.step = "create"; st.appId = ""; st.flags = {}; setS(st); _lastBanner = "";
  }

  const stopBtn = () => ({ label: L("停止", "Stop", "Henti"), fn: stopAll });
  const skipBtn = (st, step) => ({ label: L("跳过此步", "Skip this step", "Langkau langkah ini"), fn: () => _advance(st, step) });
  // 半自动步骤做完了让人自己确认（英文后台的「已开通」状态没实测过，不靠猜页面）
  const doneBtn = (st, step) => ({ label: L("已完成，继续", "Done, continue", "Selesai, teruskan"), fn: () => _advance(st, step) });

  async function _step(st) {
    const app = st.apps[st.i];
    if (!app) { setS(null); return; }
    const wa = (label) => (UI() === "zh" ? `【${st.i + 1}/${st.apps.length}·${app.name}】${label}` : `[${st.i + 1}/${st.apps.length} · ${app.name}] ${label}`);

    switch (st.step) {
      case "create": {
        // 整页重载安全：点「创建」前立 creating 标记——重载回来发现已在新应用页=建成了。
        if (st.creating && curAppId()) { st.appId = curAppId(); st.creating = false; st.createTries = 0; _advance(st, "bot"); break; }
        if (curAppId()) { nav("", ""); break; }              // 先回应用列表
        if (!clickableByText(W.createApp)) break;      // 列表页还没渲染完
        // 幂等：列表已有同名应用 → 复用它的 appId，绝不重复建（重跑安全；客户已建过就接着配）。
        const exist = existingAppId(app.name);
        if (exist) {
          st.appId = exist; st.creating = false; st.createTries = 0;
          emit("ok", `已存在同名应用，复用 ${exist}`);
          banner(wa(L("已存在同名应用，复用继续…", "An app with this name already exists — reusing it…", "Aplikasi dengan nama ini sudah wujud — menggunakannya semula…")), "#3a7d44");
          _advance(st, "bot"); break;
        }
        // 连试 3 次仍建不出（飞书弹窗改版）→ 转人工：手动建好停在新应用页，点「已建好，继续」。
        st.createTries = (st.createTries || 0) + 1;
        if (st.createTries > 3) {
          banner(wa(L(`自动建应用没成功（飞书建应用弹窗疑似改版）。请手动点${CL("创建企业自建应用", "Create Custom App")}，名称填「${app.name}」创建、停在新应用页面，再点「已建好，继续」。`,
            `Couldn't create the app automatically (the console's create dialog may have changed). Click ${CL("创建企业自建应用", "Create Custom App")}, name it “${app.name}”, create it and stay on the new app's page, then click “Created, continue”.`,
            `Aplikasi tidak dapat dicipta secara automatik (dialog cipta konsol mungkin telah berubah). Klik ${CL("创建企业自建应用", "Create Custom App")}, namakan “${app.name}”, cipta dan kekal di halaman aplikasi baharu, kemudian klik “Sudah dicipta, teruskan”.`)),
            "#c98940",
            [{ label: L("已建好，继续", "Created, continue", "Sudah dicipta, teruskan"), fn: () => { const id = curAppId(); if (id) { st.appId = id; st.creating = false; st.createTries = 0; _advance(st, "bot"); } else emit("warn", "还没进到新应用页——请先完成创建再点"); } },
             stopBtn()]);
          break;
        }
        st.creating = true; setS(st);
        try {
          const r = await createApp({ name: app.name, desc: app.desc }, { submit: true });
          st.appId = r.appId; st.creating = false; st.createTries = 0;
          banner(wa(L("应用已创建 ✓ 继续配置能力与权限…", "App created ✓ Configuring features and scopes…", "Aplikasi dicipta ✓ Mengkonfigurasi ciri dan skop…")), "#3a7d44");
          _advance(st, "bot");
        } catch (e) {
          st.creating = false; setS(st);   // 重置：不再永久空转，下一 tick 重试或转人工兜底
          throw e;
        }
        break;
      }
      case "bot": {
        if (!onPage(st.appId, "capability")) { nav(st.appId, "capability"); break; }
        // ⚠️ 别用 bodyText 含「机器人」当就绪信号——左侧菜单本身就有这仨字，页面没渲染完就会误判
        // 「无添加按钮=已启用」假跳过。改成：等真按钮出现；等 15s 还没有才当已启用继续。
        const addBtn = buttonInBlockWith(W.botBlock.slice(0, 2), W.add) || buttonInBlockWith(W.botBlock.slice(2), W.add);
        if (!addBtn) {
          st.flags.botTicks = (st.flags.botTicks || 0) + 1; setS(st);
          if (st.flags.botTicks > 10) { emit("ok", "机器人已启用（无添加按钮），继续"); _advance(st, "perms"); }
          break;
        }
        await realClick(addBtn);
        await sleep(900);
        const confirmBot = modalBtn(W.botOk);
        if (confirmBot) { await realClick(confirmBot); await sleep(800); }
        emit("ok", "已启用机器人能力");
        _advance(st, "perms");
        break;
      }
      case "perms": {
        if (!onPage(st.appId, "auth")) { nav(st.appId, "auth"); break; }
        if (!clickableByText(W.authReady)) break;
        _advance(st, "permsWait");
        await grantScopesSemiAuto(app.scopes || [], { quiet: true });
        break;
      }
      case "permsWait": {
        const scopes = app.scopes || [];
        const got = scopes.filter(bodyHasCode);
        if (scopes.length && got.length === scopes.length && !grantPanelOpen()) {
          banner(wa(L("权限已全部开通 ✓", "All scopes enabled ✓", "Semua skop didayakan ✓")), "#3a7d44");
          _advance(st, "verify");
          break;
        }
        banner(wa(consoleZh() ? L(`开通权限 ${got.length}/${scopes.length}：面板搜索框里 Ctrl+V 粘贴权限码→勾选→换下一个，全勾完点「确认开通权限」。\n权限码：${scopes.join("  ")}`,
            permsText(scopes, true, grantPanelOpen()), permsText(scopes, true, grantPanelOpen())) : permsText(scopes, true, grantPanelOpen())),
          "#c98940",
          [{ label: L("重新复制权限码", "Copy scopes again", "Salin skop semula"), fn: () => { try { navigator.clipboard.writeText(scopes.join("\n")); } catch (_) { /* ignore */ } } },
           doneBtn(st, "verify"), skipBtn(st, "verify"), stopBtn()]);
        break;
      }
      case "verify": {
        if (!onPage(st.appId, "event")) { nav(st.appId, "event?tab=safe"); break; }
        if (!/Verification Token/i.test(bodyText())) {
          // URL 参数切不动 tab（新版控制台）→ 直接真实点击「加密策略」标签；再不行转人工。
          st.flags.vtTicks = (st.flags.vtTicks || 0) + 1; setS(st);
          if (st.flags.vtTicks === 4 || st.flags.vtTicks === 10) {
            const tab = clickableByText(W.tabSafe);
            if (tab) await realClick(tab);
          }
          if (st.flags.vtTicks > 20) {
            banner(wa(L(`自动打开${CL("加密策略", "Encryption Strategy")}没成功：请手动点${CL("事件与回调→加密策略", "Events & Callbacks → Encryption Strategy")}，看到 Verification Token 后点「重试读取」；或复制它粘到Lucia面板后点「跳过此步」。`,
              `Couldn't open ${CL("加密策略", "Encryption Strategy")} automatically: open ${CL("事件与回调→加密策略", "Events & Callbacks → Encryption Strategy")} yourself and click “Read again” once you see the Verification Token — or copy it into the Lucia panel and click “Skip this step”.`,
              `${CL("加密策略", "Encryption Strategy")} tidak dapat dibuka secara automatik: buka ${CL("事件与回调→加密策略", "Events & Callbacks → Encryption Strategy")} sendiri dan klik “Baca semula” apabila Verification Token kelihatan — atau salin ke panel Lucia dan klik “Langkau langkah ini”.`)),
              "#c98940",
              [{ label: L("重试读取", "Read again", "Baca semula"), fn: () => { st.flags.vtTicks = 0; setS(st); _lastBanner = ""; } },
               skipBtn(st, "creds"), stopBtn()]);
          }
          break;
        }
        const r = await readVerifyToken(st.appId);
        st.vt = r.token || ""; st.ek = r.encryptKey || "";
        _advance(st, "creds");
        break;
      }
      case "creds": {
        if (!onPage(st.appId, "baseinfo")) { nav(st.appId, "baseinfo"); break; }
        if (!/App Secret/i.test(bodyText())) break;
        const r = await readCredentials(st.appId);
        // 凭证回传Lucia面板（主进程→主窗口）：面板自动填对应应用的 App ID/Secret/验签 Token。
        emit("creds", JSON.stringify({ role: app.role, app_id: r.appId, app_secret: r.appSecret || "", verify_token: st.vt || "", encrypt_key: st.ek || "" }));
        _advance(st, "credsSaveWait");
        break;
      }
      case "credsSaveWait": {
        if (st.testMode) {
          banner(wa(L("凭证已读出并回传面板（测试应用不保存进系统）。下一步演示填回调：因测试应用的验签 Token 未入后端，飞书保存回调会报「请求校验失败」——这是预期，说明验签真在工作。点「继续」。",
            "Credentials read and sent to the panel (the test app isn't saved). Next the callback is filled in as a demo: because the test app's Verification Token isn't in the backend, saving the callback will fail verification — that's expected and shows verification works. Click “Continue”.",
            "Kelayakan dibaca dan dihantar ke panel (aplikasi ujian tidak disimpan). Seterusnya panggil balik diisi sebagai demo: kerana Verification Token aplikasi ujian tiada dalam backend, menyimpan panggil balik akan gagal pengesahan — itu dijangka dan menunjukkan pengesahan berfungsi. Klik “Teruskan”.")),
            "#c98940", [{ label: L("继续", "Continue", "Teruskan"), fn: () => _advance(st, "webhook") }, stopBtn()]);
        } else {
          banner(wa(L("凭证已自动填回Lucia面板 ✓ 请回Lucia面板点该应用的「校验并保存·立即上线」，保存成功后回这里点「已保存，继续」。（先保存，飞书才肯收回调地址——保存回调时飞书会向服务器发验签。）",
            "Credentials filled into the Lucia panel ✓ Go back to the Lucia panel and click this app's “Verify & save · go live”; once saved, come back and click “Saved, continue”. (Save first — the console only accepts the callback address after the server can verify it.)",
            "Kelayakan telah diisi ke panel Lucia ✓ Kembali ke panel Lucia dan klik “Sahkan & simpan · aktifkan” untuk aplikasi ini; selepas disimpan, kembali ke sini dan klik “Sudah disimpan, teruskan”. (Simpan dahulu — konsol hanya menerima alamat panggil balik selepas pelayan boleh mengesahkannya.)")),
            "#c98940", [{ label: L("已保存，继续", "Saved, continue", "Sudah disimpan, teruskan"), fn: () => _advance(st, "webhook") }, skipBtn(st, "webhook"), stopBtn()]);
        }
        break;
      }
      case "webhook": {
        // 8.4：回调地址为空（后端没给/面板没连上）→ 诚实跳过，绝不填空串装配置好了。
        if (!app.webhook_url) {
          emit("warn", "回调地址为空（Lucia面板「统一事件回调地址」没拿到）——跳过回调步");
          banner(wa(L("没拿到回调地址（Lucia面板顶部「统一事件回调地址」是空的，通常=公网隧道未配或未连后端）。先跳过此步，回调可稍后在面板手动补。",
            "No callback address (the “Unified event callback address” at the top of the Lucia panel is empty — usually the public tunnel isn't set up or the backend isn't connected). Skipping this step; you can add the callback later from the panel.",
            "Tiada alamat panggil balik (“Alamat panggil balik acara bersatu” di bahagian atas panel Lucia kosong — biasanya terowong awam belum disediakan atau backend belum disambungkan). Langkah ini dilangkau; anda boleh menambah panggil balik kemudian dari panel.")),
            "#c98940", [{ label: L("继续", "Continue", "Teruskan"), fn: () => _advance(st, "events") }, stopBtn()]);
          break;
        }
        if (!onPage(st.appId, "event") || /tab=/.test(location.search)) { nav(st.appId, "event"); break; }
        if (!clickableByText(W.addEvents)) break;
        _advance(st, "webhookWait");
        await setWebhook(st.appId, app.webhook_url, { quiet: true });
        break;
      }
      case "webhookWait": {
        const url = app.webhook_url || "";
        // 只认「保存后」的形态：页面文本里出现该地址，或**只读** input 里带着它。
        // 可编辑 input 的值不算——那只是我们刚 fillReact 进去还没保存，算数就是假成功。
        const shown = url && (bodyText().includes(url) ||
          [...document.querySelectorAll("input")].some((el) => visible(el) && el.readOnly && el.value === url));
        if (shown) { banner(wa(L("回调地址已配置 ✓", "Callback address configured ✓", "Alamat panggil balik dikonfigurasi ✓")), "#3a7d44"); _advance(st, "events"); break; }
        banner(wa(L(`把回调地址粘到${CL("事件配置→订阅方式（将事件发送至开发者服务器）", "Event Configuration → Subscription mode (Send notifications to developer's server)")}的请求地址里并保存；有${CL("回调配置", "Callback Configuration")}标签页的同样粘一遍。\n地址：${url}`,
            `Paste the callback address into the request URL under ${CL("事件配置→订阅方式（将事件发送至开发者服务器）", "Event Configuration → Subscription mode (Send notifications to developer's server)")} and save; do the same on the ${CL("回调配置", "Callback Configuration")} tab if there is one.\nAddress: ${url}`,
            `Tampal alamat panggil balik ke dalam Request URL di bawah ${CL("事件配置→订阅方式（将事件发送至开发者服务器）", "Event Configuration → Subscription mode (Send notifications to developer's server)")} dan simpan; buat yang sama pada tab ${CL("回调配置", "Callback Configuration")} jika ada.\nAlamat: ${url}`)),
          "#c98940",
          [{ label: L("重新复制地址", "Copy address again", "Salin alamat semula"), fn: () => { try { navigator.clipboard.writeText(url); } catch (_) { /* ignore */ } } },
           doneBtn(st, "events"), skipBtn(st, "events"), stopBtn()]);
        break;
      }
      case "events": {
        if (!onPage(st.appId, "event") || /tab=/.test(location.search)) { nav(st.appId, "event"); break; }
        if (!clickableByText(W.addEvents)) break;
        _advance(st, "eventsWait");
        await addEvents(st.appId, app.events || [], { quiet: true });
        break;
      }
      case "eventsWait": {
        const names = (app.events || []).map((e) => e.event || e);
        const got = names.filter(bodyHasCode);
        if (names.length && got.length === names.length && !anyModalOpen()) {
          banner(wa(L("事件已全部添加 ✓", "All events added ✓", "Semua acara ditambah ✓")), "#3a7d44");
          _advance(st, "publish");
          break;
        }
        banner(wa(L(`添加事件 ${got.length}/${names.length}：弹窗搜索框里 Ctrl+V 粘贴事件名→勾选→点${CL("添加", "Confirm")}。\n事件：${names.join("  ")}`,
            `Add events ${got.length}/${names.length}: in the dialog's search box paste the event name (Ctrl+V) → tick → click ${CL("添加", "Confirm")}.\nEvents: ${names.join("  ")}`,
            `Tambah acara ${got.length}/${names.length}: dalam kotak carian dialog tampal nama acara (Ctrl+V) → tandakan → klik ${CL("添加", "Confirm")}.\nAcara: ${names.join("  ")}`)),
          "#c98940",
          [{ label: L("重新复制事件名", "Copy event names again", "Salin nama acara semula"), fn: () => { try { navigator.clipboard.writeText(names.join("\n")); } catch (_) { /* ignore */ } } },
           doneBtn(st, "publish"), skipBtn(st, "publish"), stopBtn()]);
        break;
      }
      case "publish": {
        if (!onPage(st.appId, "version")) { nav(st.appId, "version"); break; }
        // 就绪信号=真按钮（左侧菜单也有「版本管理与发布」字样，不能拿 bodyText 当就绪）。
        // 等 30s 还没有「创建版本」按钮 → 交给 publishWait 的人工兜底横幅。
        if (!clickableByText(W.createVer)) {
          st.flags.pubTicks = (st.flags.pubTicks || 0) + 1; setS(st);
          if (st.flags.pubTicks > 20) _advance(st, "publishWait");
          break;
        }
        _advance(st, "publishWait");
        await publishVersion(st.appId, {});
        break;
      }
      case "publishWait": {
        // 提交后页面常出现「审核中/待审核/已申请」字样→自动继续；认不出就等人点「完成，下一个」。
        if (/已发布|审核中|待审核|已申请|审批中|\b(Released|Under review|Pending review|In review|Pending approval|Reviewing)\b/.test(bodyText())) {   // 8.7:免审核租户直接显示「已发布」也要自动放行
          banner(wa(L("发布申请已提交 ✓（企业管理员在飞书审批里通过后生效）", "Release request submitted ✓ (takes effect once the organization admin approves it in Lark, if review is required)",
            "Permohonan penerbitan dihantar ✓ (berkuat kuasa selepas pentadbir organisasi meluluskannya dalam Lark, jika semakan diperlukan)")), "#3a7d44");
          _nextApp(st);
          break;
        }
        // 「创建版本」若整页跳到独立表单页，publishVersion 的 await 会随旧页面卸载而死——
        // 重载后在这里接手：认出版本表单（有版本号/更新说明字段）就补填+保存+申请（只干一次）。
        if (!st.flags.pubForm && (fieldNearLabel(W.verNo, "input") || fieldNearLabel(W.verNote, "textarea"))) {
          st.flags.pubForm = 1; setS(st);
          await fillVersionForm("1.0.0", verNote());
          const save = modalBtn(W.save) || clickableByText(W.save);
          if (save) { save.click(); await sleep(1500); }
          const apply = clickableByText(W.apply);
          if (apply) { apply.click(); await sleep(900); }
          const cf = modalBtn(W.applyOk);
          if (cf) { cf.click(); await sleep(900); }
          break;
        }
        banner(wa(L(`请确认版本表单已${CL("保存", "Save")}并点了${CL("申请线上发布", "Submit for release")}（缺啥按页面提示补全），然后点「完成，下一个」。发布要企业管理员审核——通常就是您，在飞书「工作台-审批」通过即可。`,
            `Make sure the version form is saved (${CL("保存", "Save")}) and ${CL("申请线上发布", "Submit for release")} has been clicked (fill in anything the page asks for), then click “Done, next”. If review is required, the organization admin (usually you) approves it in Lark.`,
            `Pastikan borang versi telah disimpan (${CL("保存", "Save")}) dan ${CL("申请线上发布", "Submit for release")} telah diklik (isi apa-apa yang diminta halaman), kemudian klik “Selesai, seterusnya”. Jika semakan diperlukan, pentadbir organisasi (biasanya anda) meluluskannya dalam Lark.`)),
          "#c98940", [{ label: L("完成，下一个", "Done, next", "Selesai, seterusnya"), fn: () => _nextApp(st) }, stopBtn()]);
        break;
      }
      default:
        emit("warn", `未知步骤 ${st.step}，已停止`);
        setS(null);
    }
  }

  let _busy = false;
  async function _tick() {
    if (_busy) return;
    const st = S();
    if (!st) return;
    _busy = true;
    try { await _step(st); }
    catch (e) {
      emit("err", `步骤 ${st.step} 出错：${e.message}`);
      snapshot(`err-${st.step}`);
      // 判断模型给报错归类（缺权限/验证码/网络/重复/其它）→ 横幅上多一句人话，告诉客户该干嘛。拿不到就不加。
      let hint = "";
      try {
        const r = await judge("error", { page_text: pageText() });
        hint = r && r.kind ? ({
          permission: L("看起来是当前飞书账号没有管理权限——换管理员账号登录后「重试」。", "This account doesn't seem to have admin rights — sign in with an admin account, then click “Retry”.",
            "Akaun ini nampaknya tiada hak pentadbir — log masuk dengan akaun pentadbir, kemudian klik “Cuba lagi”."),
          captcha: L("飞书要求验证（验证码/扫码）——在窗口里完成验证后点「重试」。", "The console is asking for verification (code or QR scan) — complete it in the window, then click “Retry”.",
            "Konsol meminta pengesahan (kod atau imbasan QR) — selesaikan dalam tetingkap, kemudian klik “Cuba lagi”."),
          network: L("像是网络或飞书服务问题——稍等几秒点「重试」。", "Looks like a network or console service problem — wait a few seconds and click “Retry”.",
            "Nampaknya masalah rangkaian atau perkhidmatan konsol — tunggu beberapa saat dan klik “Cuba lagi”."),
          duplicate: L("这一步看起来已经做过了——可直接「停止」后在面板点下一步。", "This step seems to be done already — you can click “Stop” and move on from the panel.",
            "Langkah ini nampaknya sudah dibuat — anda boleh klik “Henti” dan teruskan dari panel."),
        }[r.kind] || "") : "";
      } catch (_) { hint = ""; }
      banner(L(`步骤出错：${e.message}。${hint ? hint + " " : ""}可「重试」（自动）或「停止」后手动完成。`,
        `A step failed: ${e.message}. ${hint ? hint + " " : ""}Click “Retry” (automatic) or “Stop” and finish manually.`,
        `Satu langkah gagal: ${e.message}. ${hint ? hint + " " : ""}Klik “Cuba lagi” (automatik) atau “Henti” dan selesaikan secara manual.`), "#b03a3a",
        [{ label: L("重试", "Retry", "Cuba lagi"), fn: () => { _lastBanner = ""; } }, stopBtn()]);
    }
    finally { _busy = false; }
  }

  // ──────────────────────── 联调保留：权限半自动单测 ────────────────────────
  const GRANT_SCOPES = ["im:message", "im:message:send_as_bot", "im:resource", "im:chat", "bitable:app", "docx:document", "drive:drive", "calendar:calendar"];
  async function testGrant() {
    if (!/\/auth/.test(location.href)) { emit("err", "请先进某应用「权限管理」页"); return { ok: false }; }
    return await grantScopesSemiAuto(GRANT_SCOPES);
  }

  // ──────────────────────── 导出 + 驱动器启动 ────────────────────────
  const QKFeishu = {
    _v: "8.9-judge-lark",
    sleep, clip, emit, visible, elsByText, clickableByText, waitFor, waitText,
    fillReact, buttonInBlockWith, fieldNearLabel, valueNearLabel, curAppId, goto, banner, snapshot,
    realClick, dumpModals, existingAppId, judge, pageText, clickableByIntent,
    createApp, enableBot,
    importPermissions, grantScopesSemiAuto, addEvents, setWebhook, readVerifyToken, readCredentials,
    publishVersion, startAll, startTest, stopAll, testGrant,
    consoleZh, consoleOrigin, W, L, CL, permsText, eventsText,
  };
  try { window.QKFeishu = QKFeishu; } catch (_) { /* ignore */ }
  emit("ready", `引擎已加载（v8.9-judge-lark·中英文后台·按钮原文找不到时问判断模型${typeof window.__QK_JUDGE === "function" ? "·桥在" : "·桥缺=走原路"}）`);

  // 驱动器：每 1.5s 按 sessionStorage 状态续跑（跨整页重载存活）。重复注入先清旧定时器防翻倍。
  try {
    if (window.__QK_DRIVER_IV) clearInterval(window.__QK_DRIVER_IV);
    window.__QK_DRIVER_IV = setInterval(_tick, 1500);
  } catch (_) { /* ignore */ }

  // 自动开跑判定（nonce 三态，别改错）：
  //  · 面板每次点按钮都带新 nonce → 同一页面里再点一次=「明确要重跑」→ 开跑（哪怕上一轮刚跑完）。
  //  · 整页重载后 window.__QK_AUTO_NONCE 丢了（prev=undefined）→ 只有「没跑完过」(无 DONE) 才开跑，
  //    否则跑完的链会在每次翻页后无限复活。
  //  · 正在跑（S() 有状态）→ 一律不重新开跑，驱动器自己续。
  try {
    const cfg = window.__QK_FEISHU_CFG || null;
    const done = (() => { try { return sessionStorage.getItem(DONE_KEY) === "1"; } catch (_) { return false; } })();
    if (cfg && cfg.autopilot && !S()) {
      const prev = window.__QK_AUTO_NONCE;
      window.__QK_AUTO_NONCE = cfg.nonce || 0;
      const explicitReclick = prev !== undefined && cfg.nonce && cfg.nonce !== prev;
      const firstLoad = prev === undefined && !done;
      if (explicitReclick || firstLoad) {
        if (cfg.testMode) startTest();
        else if (Array.isArray(cfg.apps) && cfg.apps.length) startAll(cfg.apps);
      }
    } else if (!S()) {
      banner(L("引擎就位。Lucia面板点「⚡ 一键自动配置」自动走全链；或此窗口手动配置（面板保留手动通道）。",
        "Ready. Click “⚡ One-click auto setup” in the Lucia panel to run the whole flow, or configure manually in this window (manual entry stays available in the panel).",
        "Sedia. Klik “⚡ Persediaan automatik satu klik” di panel Lucia untuk menjalankan keseluruhan aliran, atau konfigurasi secara manual dalam tetingkap ini (isian manual kekal tersedia di panel)."), "#c98940");
    }
  } catch (_) { /* ignore */ }

  return QKFeishu;
})();
