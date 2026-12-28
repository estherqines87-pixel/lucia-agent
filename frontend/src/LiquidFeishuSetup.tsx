// 2.0 换肤拷贝：FeishuSetup 原逻辑一行未动，仅暖金深色→紫韵白。改功能改原文件后重同步。
// ============================================================
// 飞书接入配置助手（开箱自动化）
//   Esther 引导「飞书注册完成」后打开：把 7 位 AI 同事（含只对老板的安全值守 Argus）接入客户自己的飞书。
//   · 每个应用一张卡：一键复制「权限 JSON」+「回调地址」，粘回 app_id / app_secret / 验证 token
//   · 「校验并保存」→ 后端真换 tenant_access_token 校验 → 存储 → 路由热生效 → Agent 上线
//   · 桌面端多一个「打开飞书开放平台」按钮（openExternal）；自动填充是尽力而为、随时可手动接管
//   价格红线/权限正交：本面板只做接入，不碰价格/工具权限。
// ============================================================
import { useEffect, useState } from "react";
import { api } from "./api";
import { getLang, t, td, useLang } from "./i18n";

const GOLD = "#6d28d9", AMBER = "#8b5cf6", WARM = "#1c1c22", DIM = "rgba(28,28,34,.68)";
const SANS = '"Inter", -apple-system, BlinkMacSystemFont, "SF Pro Text", "Segoe UI", "PingFang SC", "HarmonyOS Sans SC", "Microsoft YaHei UI", "Microsoft YaHei", sans-serif';
// 2.0 质感令牌：磨砂玻璃按钮（次级白玻璃 / 主级紫晕玻璃）
const GBTN: any = { background: "linear-gradient(135deg, rgba(255,255,255,.92), rgba(139,92,246,.07) 60%, rgba(255,255,255,.8))",
  border: "1px solid rgba(139,92,246,.26)", color: "#3c3c46",
  boxShadow: "inset 0 1.5px 1px rgba(255,255,255,.95), 0 4px 12px rgba(70,50,140,.10)",
  backdropFilter: "blur(18px) saturate(1.35)", WebkitBackdropFilter: "blur(18px) saturate(1.35)" };
const GPRI: any = { background: "linear-gradient(135deg, rgba(139,92,246,.30), rgba(255,255,255,.60) 55%, rgba(109,40,217,.22))",
  border: "1px solid rgba(139,92,246,.45)", color: "#6d28d9", fontWeight: 600,
  boxShadow: "inset 0 1.5px 1px rgba(255,255,255,.9), 0 6px 16px rgba(76,50,160,.16)",
  backdropFilter: "blur(20px) saturate(1.35)", WebkitBackdropFilter: "blur(20px) saturate(1.35)" };
const isDesktop = (() => { try { return !!(window as any).qkDesktop; } catch { return false; } })();

type AppSpec = {
  role: string; name: string; desc: string; scopes: string[];
  permission_json: string; webhook_url: string; configured: boolean; app_id: string;
  events?: { event: string; label: string }[];
  optional?: boolean;           // 可选应用（Argus·安全值守）：不接也算「全部接好」
  needs_encrypt_key?: boolean;  // 要多填 Encrypt Key（Argus：没有它飞书里只能发起锁定 / 踢人，确认到网页里点）
};
type Cred = { app_id: string; app_secret: string; verify_token: string; encrypt_key?: string };
// 旧后端没透传 optional / needs_encrypt_key 时按角色认（只有 Argus 是可选、要 Encrypt Key）
const isOptional = (a: AppSpec) => !!a.optional || a.role === "argus";
const needsEk = (a: AppSpec) => !!a.needs_encrypt_key || a.role === "argus";

async function copy(text: string): Promise<boolean> {
  try { await navigator.clipboard.writeText(text); return true; }
  catch { try { const ta = document.createElement("textarea"); ta.value = text; document.body.appendChild(ta); ta.select(); document.execCommand("copy"); ta.remove(); return true; } catch { return false; } }
}

function CopyBtn({ text, label }: { text: string; label: string }) {
  useLang();
  const [ok, setOk] = useState(false);
  return (
    <button onClick={async () => { if (await copy(text)) { setOk(true); setTimeout(() => setOk(false), 1500); } }}
      style={{ fontSize: 13, color: ok ? "#6d28d9" : GOLD, background: "rgba(139,92,246,.08)", border: `1px solid rgba(139,92,246,.3)`,
        borderRadius: 8, padding: "5px 10px", cursor: "pointer" }}>{ok ? t("已复制 ✓") : label}</button>
  );
}

export default function FeishuSetup({ onClose }: { onClose: () => void }) {
  useLang();
  const [apps, setApps] = useState<AppSpec[]>([]);
  const [webhook, setWebhook] = useState("");
  const [links, setLinks] = useState<{ brand: string; console_url: string; download_url: string; register_url: string }>(
    { brand: "飞书", console_url: "https://open.feishu.cn/app", download_url: "https://www.feishu.cn/download", register_url: "https://www.feishu.cn/product/enterprise" });
  const [creds, setCreds] = useState<Record<string, Cred>>({});
  const [status, setStatus] = useState<Record<string, { ok: boolean; error?: string }>>({});
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const [seedMsg, setSeedMsg] = useState("");
  const [seedBusy, setSeedBusy] = useState(false);
  const [feishuOk, setFeishuOk] = useState(false);      // 整体「飞书接入正常」
  // 助手只看"配了没"、健康页看"通不通"→凭证失效时两页打架(状态一致性红线)。live: undefined=老后端没这字段(退回 feishuOk
  // 口径) true=真探活连通 false=已配置但连不通
  const [feishuLive, setFeishuLive] = useState<boolean | undefined>(undefined);
  const [feishuWhy, setFeishuWhy] = useState("");
  const [teamChat, setTeamChat] = useState("");          // 已建的 AI 团队群 chat_id
  const [chatMsg, setChatMsg] = useState("");
  const [chatBusy, setChatBusy] = useState(false);

  // 一键拉 AI 团队群：凭证保存时会自动拉；这里是失败/老板后来绑飞书的重试入口
  const pullChat = async () => {
    if (chatBusy) return;
    setChatBusy(true); setChatMsg(t("正在飞书里建群拉人…"));
    try {
      const r = await api.feishuTeamChat();
      if (r?.ok) {
        setTeamChat(r.chat_id || "");
        // 老板没绑飞书时群里只有机器人、老板打开飞书什么都看不到——别再无脑报喜误导。
        setChatMsg(r.boss_bound === false
          ? t("群建好了，但你还没绑飞书、暂时进不去。请到「员工管理」拿认领码，在飞书给任意 AI 同事发「绑定 认领码」，绑好后再点一次这里就自动把你拉进群。")
          : t("AI 团队群已就绪 ✓ 打开飞书即可看到，@任意同事直接派活"));
      }
      else setChatMsg(t("拉群未完成：") + (r?.error || t("请确认至少一个应用已接入")));
    } catch { setChatMsg(t("拉群失败，请确认飞书已接好后重试")); }
    setChatBusy(false);
  };

  // 一键建好全部业务台账（17 张多维表格）——需先接好带「多维表格」权限的飞书应用（小赵/小王/小李/老周）。
  const seedLedgers = async () => {
    if (seedBusy) return;
    setSeedBusy(true); setSeedMsg(t("正在飞书里创建业务台账…（约 1 分钟）"));
    try {
      const r = await api.ledgersSeedAll();
      const created = (r?.created || []).length;
      const existed = (r?.existed || []).length;
      if (r?.skipped) setSeedMsg(t("请先接好至少一个带「多维表格」权限的飞书应用，再建台账"));
      else {
        // 可见性如实播报：分享成功→老板云文档「与我共享」可见；没绑飞书/缺权限→说清补法
        const sh = r?.share || {};
        const vis = sh.boss_shared
          ? t(" ✓ 已分享给老板（飞书云文档「与我共享」里可见）")
          : sh.link_share
            ? t(" ✓ 员工点 AI 消息里的台账蓝链即可打开")
            : (sh.reason ? "（" + sh.reason + "）" : t("（台账入口=AI 消息里的蓝链）"));
        setSeedMsg(t("已就绪 ") + (created + existed) + t(" 张业务台账") + vis + t("，AI 自动写入记录"));
      }
    } catch { setSeedMsg(t("建台账失败，请确认飞书已接好后重试")); }
    setSeedBusy(false);
  };

  // 填写草稿本地暂存（回飞书复制→回来点没了→再打开要重新粘贴的痛点）。切走再回来不丢。（安全）：草稿含飞书 App Secret（比
  // 登录密码值钱：能读全部台账、以 AI 同事身份发消息）——**只活在"填一半切走"的窗口里**：校验保存成功后立刻清掉该应用的草
  // 稿，全部配好则整个 KEY 删除。原来永不清 → secret 明文永久躺在 localStorage，XSS/共享电脑/profile 备份都能捞走。
  const DRAFT_KEY = "qk_feishu_cred_draft";
  const loadDraft = (): Record<string, Cred> => { try { return JSON.parse(localStorage.getItem(DRAFT_KEY) || "{}") || {}; } catch { return {}; } };
  const saveDraft = (c: Record<string, Cred>) => { try { localStorage.setItem(DRAFT_KEY, JSON.stringify(c)); } catch { /* ignore */ } };
  const clearDraft = (roles?: string[]) => {
    try {
      if (!roles || !roles.length) { localStorage.removeItem(DRAFT_KEY); return; }
      const d = loadDraft();
      roles.forEach((r) => { delete d[r]; });
      if (Object.keys(d).length) saveDraft(d); else localStorage.removeItem(DRAFT_KEY);
    } catch { /* ignore */ }
  };

  const load = async () => {
    try {
      const r = await api.feishuSetup();
      setApps(r?.apps || []); setWebhook(r?.webhook_url || "");
      setFeishuOk(!!r?.feishu_ok); setTeamChat(r?.team_chat_id || "");
      setFeishuLive(r?.feishu_live === undefined ? undefined : !!r.feishu_live);
      setFeishuWhy(String(r?.feishu_why || ""));
      if (r?.console_url) setLinks({ brand: r.brand || "飞书", console_url: r.console_url, download_url: r.download_url, register_url: r.register_url });
      const draft = loadDraft();
      const init: Record<string, Cred> = {};
      (r?.apps || []).forEach((a: AppSpec) => {
        const d = draft[a.role] || {};   // 优先回填本地草稿（用户填了一半切走的）
        init[a.role] = { app_id: d.app_id || a.app_id || "", app_secret: d.app_secret || "", verify_token: d.verify_token || "",
          ...(needsEk(a) ? { encrypt_key: d.encrypt_key || "" } : {}) };
      });
      setCreds(init);
    } catch { setErr(t("读取配置信息失败，请稍后重试")); }
  };
  useEffect(() => { load(); /* eslint-disable-next-line react-hooks/exhaustive-deps */ }, []);

  const setC = (role: string, k: keyof Cred, v: string) =>
    setCreds((c) => {
      const next = { ...c, [role]: { ...(c[role] || { app_id: "", app_secret: "", verify_token: "" }), [k]: v } };
      saveDraft(next);   // 每次改动即存草稿
      return next;
    });

  // ── 桌面端 RPA（v8 全链）：引擎进度/凭证回传 ──
  // type='creds' → 自动把读到的 App ID/Secret/验签 Token 填进对应应用卡（走草稿同一通道，保存成功即清）；
  // 其余类型显示成一行进度（配置窗口里也有横幅，这里是主面板侧的镜像）。
  const [rpaLog, setRpaLog] = useState("");
  useEffect(() => {
    const d = (window as any).qkDesktop;
    if (!d?.onFeishuRpa) return;
    const off = d.onFeishuRpa((p: { type?: string; msg?: string }) => {
      try {
        if (!p?.type) return;
        if (p.type === "creds") {
          const c = JSON.parse(p.msg || "{}");
          if (c.role === "test") {
            setRpaLog(t("试跑读到凭证：") + (c.app_id || "?") + (c.app_secret ? " · Secret✓" : " · Secret✗") + (c.verify_token ? " · Token✓" : " · Token✗"));
            return;
          }
          if (!c.role) return;
          setCreds((prev) => {
            const old = prev[c.role] || { app_id: "", app_secret: "", verify_token: "" };
            const next = { ...prev, [c.role]: {
              app_id: c.app_id || old.app_id,
              app_secret: c.app_secret || old.app_secret,
              verify_token: c.verify_token || old.verify_token,
              ...(old.encrypt_key ? { encrypt_key: old.encrypt_key } : {}) } };
            saveDraft(next);
            return next;
          });
          setRpaLog(t("凭证已自动填入 ") + c.role + t(" 的卡片，请点它的「校验并保存 · 立即上线」"));
        } else if (["step", "ok", "warn", "err"].includes(p.type)) {
          setRpaLog(`${p.type === "err" ? "⚠ " : p.type === "warn" ? "△ " : ""}${td(p.msg || "")}`);   // 引擎进度提示（中文）按界面语言显示
        }
      } catch { /* ignore */ }
    });
    return off;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // 一键自动配置（桌面端 RPA·全链状态机）：把未接入应用的规格传给引擎——自动建应用/启用机器人/
  // 读凭证回填/填回调/建版本发布；权限和事件两步飞书防自动化，按配置窗口的横幅提示粘贴勾选即可。
  const autoConfig = () => {
    const d = (window as any).qkDesktop;
    if (!d?.openFeishuConsole) return;
    // #11:失效应用(飞书侧被删/Secret重置·live===false)视同待配置——原来只看"配没配过",
    // 应用被删后一键按钮拒绝重跑=「全部已接入」骗人且没有重配出路。
    const todo = apps.filter((a) => !a.configured || (a as any).live === false);
    if (!todo.length) { setErr(t("全部应用已接入且连通正常，无需自动配置")); return; }
    setErr("");
    d.openFeishuConsole({ autopilot: true, nonce: Date.now(), webhook, console_url: links.console_url, lang: getLang(),
      apps: todo.map((a) => ({ role: a.role, name: a.name, desc: a.desc, scopes: a.scopes,
        events: a.events || [], webhook_url: a.webhook_url || webhook })) });
  };
  // 全链试跑：建一个「ZZLucia全链试跑-验完删」测试应用走完整链（不写系统配置），验流程用。
  const autoTest = () => {
    const d = (window as any).qkDesktop;
    if (!d?.openFeishuConsole) return;
    // 没连上后端时 webhook/apps 是空的——试跑仍能走，但回调步会没有地址可填（引擎会诚实跳过）。
    if (!webhook || !apps.length) setErr(t("提示：还没拿到消息接收地址（系统未连接或对外网络未配好），试跑的「填地址」步会先跳过。"));
    const base = apps[0];
    d.openFeishuConsole({ autopilot: true, testMode: true, nonce: Date.now(), webhook, console_url: links.console_url, lang: getLang(),
      apps: base ? [{ role: base.role, name: base.name, desc: base.desc, scopes: base.scopes,
        events: base.events || [], webhook_url: base.webhook_url || webhook }] : [] });
  };

  // 单个 Agent「校验并保存·立即上线」（不用拉到底部统一保存·配一个上一个）
  const saveOne = async (role: string) => {
    const c = creds[role] || { app_id: "", app_secret: "", verify_token: "" };
    if (!c.app_id || !c.app_secret) { setErr(t("请先填写该应用的 App ID 和 App Secret")); return; }
    setErr(""); setBusy(true);
    try {
      const r = await api.feishuSaveCredentials([{ role, ...c }]);
      const st: Record<string, any> = { ...status };
      const okRoles: string[] = [];
      (r?.results || []).forEach((x: any) => { st[x.role] = { ok: x.ok, error: x.error }; if (x.ok) okRoles.push(x.role); });
      setStatus(st);
      clearDraft(okRoles);   // 安全：校验通过即从 localStorage 抹掉该应用的 secret 草稿
      await load();          // 刷新 configured 徽标
    } catch { setErr(t("提交失败，请检查网络后重试")); }
    setBusy(false);
  };

  const save = async () => {
    // 只提交填了 app_id+app_secret 的（可分批，先配几个也能先上线几个）
    const items = apps.map((a) => creds[a.role]).map((c, i) => ({ role: apps[i].role, ...c }))
      .filter((it) => it.app_id && it.app_secret);
    if (!items.length) { setErr(t("请至少填写一个应用的 App ID 和 App Secret")); return; }
    setErr(""); setBusy(true);
    try {
      const r = await api.feishuSaveCredentials(items);
      const st: Record<string, any> = {};
      const okRoles: string[] = [];
      (r?.results || []).forEach((x: any) => { st[x.role] = { ok: x.ok, error: x.error }; if (x.ok) okRoles.push(x.role); });
      setStatus(st);
      clearDraft(okRoles);   // 安全：校验通过的应用，secret 草稿即刻从 localStorage 抹掉
      await load();          // 刷新 configured 徽标
    } catch { setErr(t("提交失败，请检查网络后重试")); }
    setBusy(false);
  };

  const openExt = (url: string) => {
    try {
      const d = (window as any).qkDesktop;
      if (d?.openExternal) { d.openExternal(url); return; }
    } catch { /* fall through */ }
    window.open(url, "_blank");
  };
  const openConsole = () => {
    // 桌面端：在应用内开飞书开放平台窗口（客户自己登录·可见，与本面板并排用）；
    // 浏览器端：新开标签页。
    try {
      const d = (window as any).qkDesktop;
      if (d?.openFeishuConsole) { d.openFeishuConsole({ console_url: links.console_url, lang: getLang() }); return; }   // 海外 Lark 开 open.larksuite.com
    } catch { /* fall through */ }
    openExt(links.console_url);
  };

  // ── 界面：三步、一句话一步、一个主按钮；
  //    所有技术细节（App ID/Secret/权限/事件/回调地址）折进「手动填写（给技术人员）」。逻辑与接口零改动。
  const [manual, setManual] = useState(false);
  const liveOf = (a: AppSpec) => (a as any).live as boolean | undefined;
  const doneApps = apps.filter((a) => a.configured && liveOf(a) !== false);
  const brokenApps = apps.filter((a) => a.configured && liveOf(a) === false);
  // 可选应用（Argus）不算进「全部接好」——老客户升级后多出这张卡，不该一直显示没接完；按钮要等它也接好才变灰
  const required = apps.filter((a) => !isOptional(a));
  const allDone = required.length > 0 && required.every((a) => doneApps.includes(a));
  const optPending = apps.filter((a) => isOptional(a) && !doneApps.includes(a));
  const everyDone = allDone && !optPending.length;
  const stepCard = (n: string, title: string, done: boolean, body: React.ReactNode) => (
    <div style={{ display: "flex", gap: 14, padding: "14px 16px", borderRadius: 16,
      background: done ? "rgba(139,92,246,.06)" : "rgba(255,255,255,.55)", border: `1px solid ${done ? "rgba(139,92,246,.28)" : "rgba(28,28,34,.08)"}` }}>
      <div style={{ width: 34, height: 34, borderRadius: "50%", flexShrink: 0, display: "grid", placeItems: "center", fontWeight: 700, fontSize: 15,
        color: done ? "#ffffff" : GOLD, background: done ? "linear-gradient(135deg,#6d28d9,#8b5cf6)" : "rgba(139,92,246,.10)", border: done ? "none" : "1px solid rgba(139,92,246,.3)" }}>
        {done ? "✓" : n}</div>
      <div style={{ flex: 1, minWidth: 0 }}>
        <div style={{ fontSize: 15.5, fontWeight: 700, color: WARM, marginBottom: 4 }}>{title}</div>
        {body}
      </div>
    </div>
  );
  const row = (label: React.ReactNode, right: React.ReactNode) => (
    <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 10, padding: "7px 0", borderTop: "1px solid rgba(28,28,34,.06)" }}>
      <span style={{ fontSize: 14, color: WARM }}>{label}</span><span style={{ fontSize: 13, display: "inline-flex", alignItems: "center", gap: 6 }}>{right}</span>
    </div>
  );
  const dotOk = <span style={{ width: 8, height: 8, borderRadius: "50%", background: "radial-gradient(circle at 35% 30%, #d6c7fb, #8b5cf6 75%)", animation: "qkGlowP 2.6s ease-in-out infinite" }} />;
  const dotBad = <span style={{ width: 8, height: 8, borderRadius: "50%", background: "radial-gradient(circle at 35% 30%, #f5b5b2, #e5484d 75%)", animation: "qkGlowR 2.6s ease-in-out infinite" }} />;
  const dotNo = <span style={{ width: 8, height: 8, borderRadius: "50%", background: "#c9c9d4" }} />;

  return (
    <div onClick={onClose} style={{ position: "fixed", inset: 0, zIndex: 1000, background: "rgba(28,22,44,.30)",
      backdropFilter: "blur(22px) saturate(1.35)", WebkitBackdropFilter: "blur(22px) saturate(1.35)",
      display: "flex", alignItems: "flex-start", justifyContent: "center", padding: "4vh 16px", overflowY: "auto",
      pointerEvents: "auto" }}>
      <div style={{ position: "fixed", width: 560, height: 560, borderRadius: "50%", left: "8%", top: "-10%", pointerEvents: "none",
        background: "radial-gradient(circle, rgba(167,139,250,.5), transparent 62%)", filter: "blur(70px)" }} />
      <style>{"@keyframes qkGlowP{0%,100%{box-shadow:0 0 5px 1px rgba(139,92,246,.35)}50%{box-shadow:0 0 15px 5px rgba(139,92,246,.8)}}@keyframes qkGlowR{0%,100%{box-shadow:0 0 5px 1px rgba(229,72,77,.35)}50%{box-shadow:0 0 15px 5px rgba(229,72,77,.85)}}"}</style>
      <div onClick={(e) => e.stopPropagation()} style={{ width: "min(640px,96vw)", position: "relative",
        background: "linear-gradient(150deg, rgba(255,255,255,.80), rgba(248,246,254,.68) 55%, rgba(255,255,255,.76))",
        border: "1px solid rgba(255,255,255,.85)", borderRadius: 26, padding: "22px 22px 20px", fontFamily: SANS,
        boxShadow: "0 40px 110px rgba(40,25,90,.30), 0 4px 18px rgba(60,60,90,.10), inset 0 1.5px 0 rgba(255,255,255,.95)",
        backdropFilter: "blur(46px) saturate(1.65)", WebkitBackdropFilter: "blur(46px) saturate(1.65)" }}>

        {/* 标题 + 总状态 */}
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 14 }}>
          <div style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
            <div style={{ fontSize: 19, fontWeight: 700, color: WARM }}>{t("把 AI 同事接进飞书")}</div>
            {(() => {
              const bad = feishuOk && feishuLive === false; const good = feishuOk && feishuLive !== false;
              return <span title={bad ? feishuWhy : ""} style={{ fontSize: 13, fontWeight: 600, color: good ? "#6d28d9" : bad ? "#b4232b" : DIM, display: "inline-flex", alignItems: "center", gap: 7,
                background: good ? "rgba(139,92,246,.10)" : bad ? "rgba(229,72,77,.08)" : "rgba(28,28,34,.05)", borderRadius: 999, padding: "3px 10px" }}>
                {good ? dotOk : bad ? dotBad : dotNo}{good ? t("已接入，正常运行") : bad ? t("接入过，现在连不上") : t("还没接入")}</span>;
            })()}
          </div>
          <span onClick={onClose} style={{ cursor: "pointer", color: DIM, fontSize: 20, lineHeight: 1 }}>✕</span>
        </div>

        <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
          {/* ① 飞书账号 */}
          {stepCard("1", t("有飞书账号"), feishuOk || apps.some((a) => a.configured), (
            <div style={{ fontSize: 13.5, color: DIM, lineHeight: 1.6 }}>
              {t("公司已经在用飞书的，这一步跳过。还没有的：")}
              <span onClick={() => openExt(links.download_url)} style={{ color: GOLD, cursor: "pointer", fontWeight: 600 }}>{t("下载飞书")}</span>
              {" · "}
              <span onClick={() => openExt(links.register_url)} style={{ color: GOLD, cursor: "pointer", fontWeight: 600 }}>{t("注册公司")}</span>
              <span>{t("（免费，约 10 分钟；海外用 Lark）")}</span>
            </div>
          ))}

          {/* ② 一键接入 */}
          {stepCard("2", t("一键接入 7 位 AI 同事"), allDone, (
            <div>
              {isDesktop ? (
                <>
                  <div style={{ fontSize: 13.5, color: DIM, lineHeight: 1.6, marginBottom: 10 }}>
                    {everyDone ? t("全部接好了。") : allDone ? t("必需的同事都接好了。安全值守 Argus 是可选的：要在飞书里私聊它，再点一次按钮把它也接上。")
                      : t("点下面的按钮，系统自动完成；中间会有两次让你按提示粘贴一下，全程约 5 分钟。")}
                  </div>
                  <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center" }}>
                    <button onClick={autoConfig} disabled={everyDone} style={{ fontSize: 14.5, fontWeight: 700, color: "#ffffff", opacity: everyDone ? 0.45 : 1,
                      background: "linear-gradient(135deg,#6d28d9,#8b5cf6)", border: "none", borderRadius: 12, padding: "11px 20px", cursor: everyDone ? "default" : "pointer",
                      boxShadow: "0 8px 22px rgba(109,40,217,.28)" }}>
                      {brokenApps.length ? t("⚡ 重新接入") : t("⚡ 一键接入")}</button>
                    <span onClick={openConsole} style={{ fontSize: 13, color: DIM, cursor: "pointer", textDecoration: "underline" }}>{t("打开飞书后台")}</span>
                  </div>
                </>
              ) : (
                <div style={{ fontSize: 13.5, color: DIM, lineHeight: 1.6 }}>
                  {t("一键接入要在 Lucia 桌面版里点（电脑上装的那个）。网页上只能手动填，见下方「手动填写」。")}
                </div>
              )}
              {rpaLog && <div style={{ fontSize: 13, color: GOLD, background: "rgba(139,92,246,.07)", borderRadius: 10, padding: "8px 11px", marginTop: 10, wordBreak: "break-all" }}>{rpaLog}</div>}
              {err && <div style={{ fontSize: 13, color: "#d63a2a", marginTop: 8 }}>{err}</div>}
              {apps.length > 0 && (
                <div style={{ marginTop: 10 }}>
                  {apps.map((a) => row(
                    <span><b>{t(a.name)}</b><span style={{ color: DIM, fontSize: 12.5 }}>{" · "}{t(a.desc).split(/[。；;]/)[0]}</span></span>,
                    a.configured ? (liveOf(a) === false
                      ? <span style={{ color: "#b4232b" }} title={t((a as any).live_why || "")}>{dotBad}{t("需重新接入")}</span>
                      : <span style={{ color: "#6d28d9" }}>{dotOk}{t("已接入")}</span>)
                      : <span style={{ color: DIM }}>{dotNo}{t("待接入")}</span>,
                  ))}
                </div>
              )}
            </div>
          ))}

          {/* ③ 自动建台账与群 */}
          {stepCard("3", t("台账和团队群自动建好"), allDone && !!teamChat, (
            <div>
              <div style={{ fontSize: 13.5, color: DIM, lineHeight: 1.6 }}>
                {t("接入成功的那一刻，系统自动建好全部业务台账，并在飞书里拉一个 AI 团队群，打开飞书 @ 任意同事就能派活。")}
              </div>
              {(seedMsg || chatMsg) && (
                <div style={{ marginTop: 6, display: "flex", flexDirection: "column", gap: 3 }}>
                  {seedMsg && <span style={{ fontSize: 13, color: seedMsg.includes("✓") ? "#6d28d9" : WARM }}>{seedMsg}</span>}
                  {chatMsg && <span style={{ fontSize: 13, color: chatMsg.includes("✓") ? "#6d28d9" : WARM }}>{chatMsg}</span>}
                </div>
              )}
              {apps.some((a) => a.configured) && (
                <div style={{ display: "flex", gap: 8, marginTop: 8, flexWrap: "wrap" }}>
                  <button onClick={seedLedgers} disabled={seedBusy} style={{ ...btnGhost, fontSize: 13, padding: "6px 12px", opacity: seedBusy ? 0.6 : 1 }}>
                    {seedBusy ? t("创建中…") : t("没建好？补建台账")}</button>
                  <button onClick={pullChat} disabled={chatBusy} style={{ ...btnGhost, fontSize: 13, padding: "6px 12px", opacity: chatBusy ? 0.6 : 1 }}>
                    {chatBusy ? t("建群中…") : (teamChat ? t("把我拉进群") : t("没建群？补拉群"))}</button>
                </div>
              )}
            </div>
          ))}
        </div>

        {/* 手动填写（折叠·给技术人员） */}
        <div style={{ marginTop: 14 }}>
          <span onClick={() => setManual((v) => !v)} style={{ fontSize: 13, color: DIM, cursor: "pointer", userSelect: "none" }}>
            {manual ? "▾ " : "▸ "}{t("手动填写（给技术人员）")}</span>
          {manual && (
            <div style={{ marginTop: 10, display: "flex", flexDirection: "column", gap: 10 }}>
              <div style={{ display: "flex", flexWrap: "wrap", gap: 8, alignItems: "center",
                background: "rgba(139,92,246,.05)", border: "1px solid rgba(139,92,246,.16)", borderRadius: 12, padding: "10px 12px" }}>
                <span style={{ fontSize: 13, color: WARM }}>{t("消息接收地址（所有应用都填这一个）")}</span>
                <code style={{ fontSize: 12.5, color: GOLD, flex: 1, minWidth: 160, wordBreak: "break-all" }}>{webhook || t("（公网地址就绪后自动填）")}</code>
                <CopyBtn text={webhook} label={t("复制地址")} />
                {isDesktop && (() => { try { return localStorage.getItem("qk_rpa_debug") === "1"; } catch { return false; } })() &&
                  <button onClick={autoTest} style={{ fontSize: 12.5, color: DIM, background: "transparent", border: "1px solid rgba(28,28,34,.10)", borderRadius: 8, padding: "6px 10px", cursor: "pointer" }}>{t("🧪 全链试跑")}</button>}
              </div>
              {apps.map((a) => {
                const st = status[a.role]; const c = creds[a.role] || { app_id: "", app_secret: "", verify_token: "" };
                return (
                  <div key={a.role} style={{ background: "rgba(28,28,34,.03)", border: `1px solid ${a.configured ? "rgba(139,92,246,.35)" : "rgba(28,28,34,.07)"}`, borderRadius: 14, padding: "12px 14px" }}>
                    <div style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 8, flexWrap: "wrap" }}>
                      <span style={{ fontSize: 15, fontWeight: 700, color: WARM }}>{t(a.name)}</span>
                      <span style={{ flex: 1 }} />
                      <button title={t("头像不预设——打开该应用后台，上传贵司自选的头像图片")}
                        onClick={() => openExt(a.app_id ? `${links.console_url}/${a.app_id}/baseinfo` : links.console_url)}
                        style={{ fontSize: 12.5, color: GOLD, background: "rgba(139,92,246,.08)", border: "1px solid rgba(139,92,246,.3)", borderRadius: 8, padding: "5px 10px", cursor: "pointer" }}>{t("上传头像")}</button>
                      {a.configured && a.app_id && (
                        <button onClick={() => openExt(`${links.console_url}/${a.app_id}/baseinfo`)}
                          style={{ fontSize: 12.5, color: GOLD, background: "rgba(139,92,246,.08)", border: "1px solid rgba(139,92,246,.3)", borderRadius: 8, padding: "5px 10px", cursor: "pointer" }}>{t("该应用后台")}</button>
                      )}
                      <CopyBtn text={a.permission_json} label={t("复制权限配置")} />
                    </div>
                    {a.configured && liveOf(a) === false && (
                      <div style={{ fontSize: 13, color: "#8b5cf6", background: "rgba(224,180,90,.08)", border: "1px solid rgba(224,180,90,.3)", borderRadius: 10, padding: "8px 11px", marginBottom: 10, lineHeight: 1.7 }}>
                        {t("检测到该应用在飞书侧已失效（应用被删除/停用，或 App Secret 被重置）。重新接入：")}
                        {t("① 应用被误删 → 桌面端点「⚡ 一键自动配置」重建，或手动新建应用后把新 App ID/Secret 填到下方保存，立即生效；")}
                        {t("② 应用只是被停用 → 到飞书管理后台重新启用即可，无需改配置；")}
                        {t("③ 只是重置了 Secret → 把新 Secret 填到下方保存即可。")}
                      </div>
                    )}
                    {(a.events || []).length > 0 && (
                      <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", gap: 8, marginBottom: 10,
                        background: "rgba(255,255,255,.6)", border: "1px solid rgba(139,92,246,.14)", borderRadius: 9, padding: "7px 10px" }}>
                        <span style={{ fontSize: 12.5, color: DIM }}>{t("「事件与回调」要添加的事件：")}</span>
                        {(a.events || []).map((ev) => (
                          <span key={ev.event} style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
                            <code style={{ fontSize: 12.5, color: GOLD }}>{ev.event}</code>
                            <span style={{ fontSize: 12, color: DIM }}>({t(ev.label)})</span>
                            <CopyBtn text={ev.event} label={t("复制")} />
                          </span>
                        ))}
                      </div>
                    )}
                    <div style={{ display: "flex", flexWrap: "wrap", gap: 8 }}>
                      <input value={c.app_id} onChange={(e) => setC(a.role, "app_id", e.target.value)} placeholder="App ID (cli_...)" style={inputStyle} />
                      <input value={c.app_secret} onChange={(e) => setC(a.role, "app_secret", e.target.value)} placeholder="App Secret" type="password" style={inputStyle} />
                      <input value={c.verify_token} onChange={(e) => setC(a.role, "verify_token", e.target.value)} placeholder={t("验证 Token（必填·飞书「事件与回调→加密策略」页复制）")} style={{ ...inputStyle, flexBasis: "100%" }} />
                      {needsEk(a) && <input value={c.encrypt_key || ""} onChange={(e) => setC(a.role, "encrypt_key", e.target.value)} type="password"
                        placeholder={t("Encrypt Key（建议填·同一页复制；不填时锁定和踢人只能在网页里确认）")} style={{ ...inputStyle, flexBasis: "100%" }} />}
                    </div>
                    <div style={{ display: "flex", justifyContent: "flex-end", alignItems: "center", gap: 10, marginTop: 8 }}>
                      {st && <span style={{ fontSize: 13, color: st.ok ? "#6d28d9" : "#d63a2a" }}>{st.ok ? t("✓ 校验通过，已接入并上线") : `✗ ${st.error || t("校验失败")}`}</span>}
                      <button onClick={() => saveOne(a.role)} disabled={busy || !c.app_id || !c.app_secret}
                        style={{ fontSize: 13.5, fontWeight: 600, color: "#ffffff", background: `linear-gradient(135deg,${GOLD},${AMBER})`, border: "none", borderRadius: 9, padding: "7px 14px",
                          cursor: (busy || !c.app_id || !c.app_secret) ? "default" : "pointer", opacity: (busy || !c.app_id || !c.app_secret) ? 0.5 : 1 }}>
                        {t("校验并保存 · 立即上线")}</button>
                    </div>
                  </div>
                );
              })}
              <button onClick={save} disabled={busy} style={{ fontSize: 14, fontWeight: 700, color: "#ffffff", opacity: busy ? 0.6 : 1, ...GPRI, borderRadius: 12, padding: "11px", cursor: busy ? "default" : "pointer" }}>
                {busy ? t("校验中…（正在向飞书核验凭证）") : t("保存全部已填写的")}</button>
            </div>
          )}
        </div>

        <div style={{ display: "flex", justifyContent: "flex-end", marginTop: 14 }}>
          <button onClick={onClose} style={{ fontSize: 14, borderRadius: 12, padding: "10px 20px", cursor: "pointer", ...GBTN }}>{allDone ? t("完成") : t("稍后再配")}</button>
        </div>
      </div>
    </div>
  );
}

const inputStyle: React.CSSProperties = {
  flex: 1, minWidth: 150, background: "rgba(255,255,255,.65)", border: "1px solid rgba(139,92,246,.20)",
  borderRadius: 9, padding: "9px 11px", color: WARM, fontSize: 14, outline: "none", fontFamily: SANS,
};
const btnGhost: React.CSSProperties = {
  fontSize: 13.5, fontWeight: 600, borderRadius: 9, padding: "8px 14px", cursor: "pointer", ...GBTN,
};
