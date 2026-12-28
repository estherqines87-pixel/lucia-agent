// ============================================================
// 沉浸式应用外壳开场: 粒子球 → 滚轮渐进炸开/轻点 → 暖白磨砂登录卡片；hub: ChatHub(问候 + AI 团队 6 Agent + 对话框 + 快
//   捷入口·散开金粒子背景)；左缘: 鼠标滑到左边/点快捷入口 → ModuleDeck 4 卡从上到下。前景 pointerEvents:none → 鼠标穿透
//   Canvas(粒子跟手)；交互元素各自 auto。
// ============================================================
import { Suspense, useEffect, useRef, useState } from "react";
import { Canvas } from "@react-three/fiber";
import { Sparkles } from "@react-three/drei";
import { EffectComposer, Bloom, Vignette } from "@react-three/postprocessing";
import * as THREE from "three";
import ParticleMorph from "./three/ParticleMorph";
import AuthPanel, { updateRememberedPassword } from "./AuthPanel";
import ModuleDeck from "./ModuleDeck";
import ModuleDetail from "./ModuleDetail";
import ChatHub from "./ChatHub";
import { useResponsive } from "./useResponsive";
import { api, setToken, pwProblem, getApiBase, setApiBase, setAuthExpiredHandler } from "./api";
import SettingsPanel from "./SettingsPanel";
import FeishuSetup from "./FeishuSetup";
import { t, useLang } from "./i18n";

const DIM = "#b29a82";
const SANS = "'Hanken Grotesk', sans-serif", MONO = "'IBM Plex Mono', monospace";
const EASE = "cubic-bezier(.16,1,.3,1)";

const isDesktop = (() => { try { return !!(window as any).qkDesktop; } catch { return false; } })();

// 桌面应用「连接到你的服务器」（私有化核心）：每个客户填自己的私有实例域名 → 存本地 → 全程连它。
function ServerConfig({ onSaved, onCancel }: { onSaved: () => void; onCancel?: () => void }) {
  useLang();
  const [url, setUrl] = useState(getApiBase() || "https://");
  const [msg, setMsg] = useState("");
  const [busy, setBusy] = useState(false);
  const save = async () => {
    const u = url.trim().replace(/\/+$/, "");
    if (!/^https?:\/\/.+\..+/.test(u)) { setMsg(t("请输入完整地址，例：https://app.你公司域名.com")); return; }
    setBusy(true); setMsg(t("正在连接…"));
    try {
      // 探活：未登录返回 401 / 已登录 200 / 角色门 403 = 确实是本系统后端；其它状态(404/502…)= 地址不对
      const r = await fetch(u + "/api/auth/me", { method: "GET" });
      if (!(r.status === 200 || r.status === 401 || r.status === 403)) { setMsg(t("这个地址不像本系统服务器，请核对")); return; }
      setApiBase(u); setMsg(t("已连接 ✓")); onSaved();
    } catch {
      setMsg(t("连不上这个地址——请确认后端在运行、地址无误、网络可达"));
    } finally { setBusy(false); }
  };
  return (
    <div style={{ position: "fixed", inset: 0, zIndex: 30, display: "flex", alignItems: "center", justifyContent: "center",
      background: "#0b0806", backgroundImage: "radial-gradient(900px 600px at 50% 30%, rgba(232,140,74,.12), transparent 60%)",
      fontFamily: SANS, padding: 24 }}>
      <div style={{ width: "min(420px,92vw)", boxSizing: "border-box", padding: "30px 28px",
        background: "rgba(34,20,12,.7)", backdropFilter: "blur(24px)", WebkitBackdropFilter: "blur(24px)",
        border: "1px solid rgba(255,184,104,.22)", borderRadius: 22, color: "#f3e6d4" }}>
        <div style={{ fontFamily: MONO, fontSize: 11, letterSpacing: 3, color: DIM }}>{t("Lucia · AI 中控")}</div>
        <div style={{ fontSize: 23, fontWeight: 700, margin: "8px 0 6px" }}>{t("连接到你的服务器")}</div>
        <div style={{ fontSize: 12.5, color: DIM, lineHeight: 1.7, marginBottom: 18 }}>
          {t("填你公司专属的服务器地址（由 Lucia 部署时提供）。只需填一次，之后自动记住。")}
        </div>
        <input value={url} onChange={(e) => setUrl(e.target.value)} placeholder={t("https://app.你公司域名.com")} autoFocus
          onKeyDown={(e) => { if (e.key === "Enter") save(); }}
          style={{ width: "100%", boxSizing: "border-box", padding: "12px 14px", borderRadius: 12, fontSize: 14.5,
            border: "1px solid rgba(255,200,140,.25)", background: "rgba(255,255,255,.06)", color: "#f3e6d4", outline: "none" }} />
        <div onClick={busy ? undefined : save} style={{ cursor: busy ? "default" : "pointer", textAlign: "center", marginTop: 16,
          fontSize: 14.5, fontWeight: 600, color: "#3a1c08", background: "linear-gradient(135deg,#ffd9a0,#e88c4a)",
          borderRadius: 12, padding: "12px", opacity: busy ? 0.7 : 1 }}>{busy ? t("连接中…") : t("连接")}</div>
        {onCancel && <div onClick={onCancel} style={{ cursor: "pointer", textAlign: "center", fontSize: 12, color: DIM, marginTop: 12 }}>{t("取消")}</div>}
        {msg && <div style={{ fontSize: 12, color: msg.includes("✓") ? "#9bcf96" : "#e8b878", textAlign: "center", marginTop: 12 }}>{msg}</div>}
      </div>
    </div>
  );
}

export default function ImmersiveHome() {
  useLang();
  const { hoverable } = useResponsive();
  const [view, setView] = useState<"home" | "hub">("home");
  const [deckOpen, setDeckOpen] = useState(false);
  const [detail, setDetail] = useState<string | null>(null);
  const [acct, setAcct] = useState(false);
  // 沉淀收件箱提醒(KB2.0·App 顶部苹果风弹窗)——有存疑沉淀待老板确认时轻提醒;非老板/未登录/接口失败 → 静默无横幅;点 × 本次
  // 会话不再弹。
  const [inboxN, setInboxN] = useState(0);
  const [inboxDismissed, setInboxDismissed] = useState(false);
  useEffect(() => {
    let alive = true;
    const pull = async () => {
      try { const r: any = await api.evolutionReserve(); if (alive) setInboxN(Number(r?.inbox_reports || 0)); }
      catch { /* 静默 */ }
    };
    pull();
    const iv = setInterval(pull, 10 * 60 * 1000);
    return () => { alive = false; clearInterval(iv); };
  }, []);
  const [pendingAsk, setPendingAsk] = useState<string | null>(null);
  const [acctModal, setAcctModal] = useState<"" | "pw" | "feishu">("");
  const [needServer, setNeedServer] = useState(() => isDesktop && !getApiBase());
  const [settingsTab, setSettingsTab] = useState<string>("");  // ""=关闭；否则打开设置面板到对应分类
  const [fsSetupOpen, setFsSetupOpen] = useState(false);  // 设置里常驻「接入飞书」入口(#146)
  const acctName = (() => { try { return localStorage.getItem("qk_account") || t("老板"); } catch { return t("老板"); } })();
  // 登出只清会话 token，不清「记住的账号密码」（登出也清=下次照样手输，记住密码成摆设）。
  const logout = () => { api.logout().catch(() => {}); setToken(""); setView("home"); prog.current.t = 0; prog.current.d = 0; setAcct(false); };
  // 会话过期(401)→ 直接回登录页，不再伪装成「网络异常」让人干着急
  useEffect(() => { setAuthExpiredHandler(() => { setView("home"); prog.current.t = 0; prog.current.d = 0; setAcct(false); }); }, []);
  const clearChats = () => { try { Object.keys(localStorage).filter((k) => k.startsWith("qk_convs")).forEach((k) => localStorage.removeItem(k)); } catch { /* ignore */ } };
  const [pwOld, setPwOld] = useState(""); const [pwNew, setPwNew] = useState("");
  const [claim, setClaim] = useState(""); const [acctMsg, setAcctMsg] = useState("");
  const doChangePw = async () => {
    const pp = pwProblem(pwNew); if (pp) { setAcctMsg(pp); return; }
    setAcctMsg(t("提交中…"));
    try {
      await api.changePassword(pwOld, pwNew);
      updateRememberedPassword(pwNew);   // 记住的密码同步换新，否则下次自动填旧密码必失败
      setAcctMsg(t("密码已修改")); setPwOld(""); setPwNew("");
    }
    catch (e: any) { setAcctMsg(e?.status === 400 ? t("原密码不对") : t("修改失败，请重试")); }
  };
  const openFeishu = async () => {
    setAcctModal("feishu"); setAcct(false); setAcctMsg(""); setClaim("");
    try { const r = await api.feishuClaimCode(); setClaim(r?.code || ""); }
    catch { setClaim(""); }
  };
  const prog = useRef({ t: 0, d: 0 });
  const viewRef = useRef(view); viewRef.current = view;
  const cardRef = useRef<HTMLDivElement>(null);
  const hintRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const onWheel = (e: WheelEvent) => {
      if (viewRef.current !== "home") return;
      prog.current.t = Math.max(0, Math.min(1, prog.current.t + e.deltaY * 0.0011));
    };
    window.addEventListener("wheel", onWheel, { passive: true });
    let raf = 0;
    const loop = () => {
      const p = prog.current;
      p.d += (p.t - p.d) * 0.12;
      if (Math.abs(p.t - p.d) < 0.0008) p.d = p.t;
      const c = cardRef.current;
      if (c) {
        const o = Math.max(0, Math.min(1, (p.d - 0.5) / 0.5));
        c.style.opacity = o.toFixed(3);
        c.style.transform = `scale(${(0.96 + 0.04 * o).toFixed(3)}) translateY(${((1 - o) * 14).toFixed(1)}px)`;
        c.style.pointerEvents = o > 0.92 ? "auto" : "none";
      }
      const h = hintRef.current;
      if (h) {
        const now = performance.now() / 1000;
        const breath = 0.55 + 0.45 * Math.sin(now * 2.2);
        h.style.opacity = (Math.max(0, 1 - p.d * 3.0) * breath).toFixed(3);
      }
      raf = requestAnimationFrame(loop);
    };
    raf = requestAnimationFrame(loop);
    return () => { window.removeEventListener("wheel", onWheel); cancelAnimationFrame(raf); };
  }, []);

  const enter = () => { prog.current.t = 1; };
  const isHub = view === "hub";

  // 桌面端首启未配服务器 → 先填实例地址（私有化）；已配后可从账户菜单再改（带取消）
  if (needServer) return <ServerConfig onSaved={() => setNeedServer(false)} onCancel={getApiBase() ? () => setNeedServer(false) : undefined} />;

  return (
    <div style={{ position: "fixed", inset: 0, background: "#060403", overflow: "hidden", fontFamily: SANS }}>
      {/* 版本标记（构建期注入）：一眼确认刷到的是最新构建。 */}
      {/* right 66：给右下角通知铃铛(right 18·宽 40)让位，别叠在一起 */}
      <div title={`构建时间 ${__BUILD_TIME__}`} style={{ position: "fixed", right: 66, bottom: 7, zIndex: 60,
        fontFamily: MONO, fontSize: 10.5, letterSpacing: 0.5, color: "rgba(246,239,230,.36)",
        pointerEvents: "none", userSelect: "none" }}>v{__APP_VERSION__} · {__BUILD_TIME__}</div>
      {/* 拖窗与窗口控制由全局自绘 TitleBar 接管（main.tsx 渲染）。 */}
      {/* 流体粒子 Canvas（开场炸开 → 登录后散开作 hub 背景）
          id=qk-bg：配 index.html 的 `#qk-bg canvas{width/height:100%!important}` —— 让 canvas 永远填满容器，
          不受整页 zoom（字体设小=zoom0.9）影响。r3f 把 canvas 测成固定像素盒，zoom<1 会把它缩小、底部/右侧露黑缝；
          强制 100%（百分比跟随被缩放的容器）后，任何 zoom 都铺满，根治黑边。 */}
      <div id="qk-bg" style={{ position: "fixed", inset: 0, zIndex: 0, opacity: isHub ? 0.6 : 1, transition: `opacity 1.2s ${EASE}` }}>
        <Canvas
          frameloop={"always"}
          dpr={[1, Math.min(2, typeof window !== "undefined" ? window.devicePixelRatio : 1)]}
          camera={{ position: [0, 0, 6.4], fov: 45 }}
          gl={{ antialias: true, alpha: false, powerPreference: "high-performance",
            toneMapping: THREE.ACESFilmicToneMapping, toneMappingExposure: 0.95 }}
        >
          <color attach="background" args={["#060403"]} />
          <Suspense fallback={null}>
            <group position={[0, 0, 0]}>
              <ParticleMorph src={(import.meta as any).env.BASE_URL + "hero.png"} exitRef={prog} onActivate={enter} targetWidth={5.8} />
            </group>
            <Sparkles count={50} scale={[16, 10, 9]} size={1.5} speed={0.16} color="#e8b878" opacity={0.32} />
            <EffectComposer>
              <Bloom intensity={0.34} luminanceThreshold={0.55} luminanceSmoothing={0.55} mipmapBlur radius={0.62} />
              <Vignette offset={0.34} darkness={0.5} />
            </EffectComposer>
          </Suspense>
        </Canvas>
      </div>

      {/* HOME 开场（orb→form 登录） */}
      {view === "home" && (
        <div style={{ position: "absolute", inset: 0, zIndex: 2, pointerEvents: "none" }}>
          <div style={{ position: "absolute", top: 22, left: 28, right: 28, zIndex: 4, display: "flex",
            justifyContent: "flex-start", alignItems: "center", pointerEvents: "auto", opacity: 0.6 }}>
            <span style={{ fontFamily: MONO, fontSize: 12, letterSpacing: 3, color: DIM }}>{t("Lucia · AI 中控")}</span>
          </div>
          <div ref={hintRef} style={{ position: "absolute", left: 0, right: 0, bottom: "10vh", textAlign: "center",
            fontSize: 13, letterSpacing: 5, color: "rgba(246,239,230,.72)", pointerEvents: "none",
            textShadow: "0 0 20px rgba(232,140,74,.4)" }}>{t("滑 动 或 轻 触 进 入")}</div>
          <div style={{ position: "absolute", inset: 0, display: "flex", alignItems: "center", justifyContent: "center",
            padding: 20, overflowY: "auto", pointerEvents: "none" }}>
            <div ref={cardRef} style={{ opacity: 0, pointerEvents: "none", willChange: "transform, opacity" }}>
              <AuthPanel onLogin={() => setView("hub")} onRegister={() => { /* 演示 */ }} />
            </div>
          </div>
        </div>
      )}

      {/* HUB 对话式中控（登录后） */}
      {isHub && (
        <div style={{ position: "absolute", inset: 0, zIndex: 2, pointerEvents: "none",
          animation: `hubIn 1s ${EASE} both` }}>
          {/* 沉淀收件箱弹窗(KB2.0·苹果来消息风格·顶部居中滑入) */}
          {inboxN > 0 && !inboxDismissed && (
            /* 居中用 margin auto 而非 translateX(-50%)：hubIn 动画 fill both 终帧 transform:none 会永久覆盖内联 transform（同 LiquidApp 病根） */
            <div style={{ position: "absolute", top: isDesktop ? 78 : 52, left: 0, right: 0, margin: "0 auto", width: "fit-content", maxWidth: "92%",
              zIndex: 8, pointerEvents: "auto", display: "flex", alignItems: "center", gap: 10,
              background: "rgba(34,20,12,.94)", backdropFilter: "blur(18px)", WebkitBackdropFilter: "blur(18px)",
              border: "1px solid rgba(255,184,104,.28)", borderRadius: 14, padding: "10px 16px",
              boxShadow: "0 12px 32px rgba(0,0,0,.45)", animation: `hubIn .6s ${EASE} both` }}>
              <span style={{ fontSize: 15 }}>📮</span>
              <span style={{ fontSize: 12.5, color: "#f3e6d4" }}>
                {t("整理出的经验有")} <b style={{ color: "#ffb868" }}>{inboxN}</b> {t("份拿不准，请老板过目（知识库 → 待确认收件箱）")}
              </span>
              <span onClick={() => setInboxDismissed(true)} style={{ cursor: "pointer", fontSize: 13, color: "#9b8a76", padding: "0 2px" }}>✕</span>
            </div>
          )}
          {/* 顶栏：品牌 + 在线 + 账户（桌面端在自绘 TitleBar[高34] 下方·top 42 避让；网页版无标题栏→top 16，不留空带） */}
          <div style={{ position: "absolute", top: isDesktop ? 42 : 16, left: 28, right: 24, zIndex: 7, display: "flex",
            justifyContent: "space-between", alignItems: "center", pointerEvents: "auto" }}>
            <span style={{ fontFamily: MONO, fontSize: 12, letterSpacing: 3, color: DIM }}>{t("Lucia · AI 中控")}</span>
            <div style={{ display: "flex", alignItems: "center", gap: 14, position: "relative" }}>
              {/* 原绿点写死「在线」——断供/全挂时仍恒绿=假状态灯。改中性文案不再宣称状态 */}
              <span className="qk-online" style={{ fontSize: 11.5, color: "#9bcf96", display: "flex", alignItems: "center", gap: 6 }}>
                {t("AI 团队")}
              </span>
              <span onClick={() => setAcct((s) => !s)} style={{ cursor: "pointer", fontSize: 12, color: DIM,
                border: "1px solid rgba(255,200,140,.18)", padding: "4px 12px", borderRadius: 999 }}>{t("账户 ▾")}</span>
              {acct && (
                <div style={{ position: "absolute", top: 34, right: 0, width: 176, padding: 6, zIndex: 9,
                  background: "rgba(34,20,12,.96)", backdropFilter: "blur(18px)", WebkitBackdropFilter: "blur(18px)",
                  border: "1px solid rgba(255,184,104,.22)", borderRadius: 12, boxShadow: "0 12px 32px rgba(0,0,0,.5)" }}>
                  {[[t("设置"), () => { setAcct(false); setSettingsTab("account"); }],
                    ["sep1", null],
                    [t("退出登录"), logout]].map(([t, fn]: any) => (
                    fn === null
                      ? <div key={t} style={{ height: 1, background: "rgba(255,184,104,.14)", margin: "5px 8px" }} />
                      : <div key={t} onClick={fn} style={{ fontSize: 12.5, color: "#f3e6d4", padding: "9px 12px", cursor: "pointer", borderRadius: 8 }}>{t}</div>
                  ))}
                </div>
              )}
            </div>
          </div>

          {/* 对话式中控（AI 团队 + 对话框） */}
          <ChatHub ask={pendingAsk} onAsked={() => setPendingAsk(null)} />

          {/* 左缘提示 + hover 触发 + 模块卡 */}
          {hoverable ? (
            <div style={{ position: "absolute", left: 14, top: "50%", transform: "translateY(-50%)",
              writingMode: "vertical-rl", fontSize: 11, letterSpacing: 3, color: "rgba(255,255,255,.3)",
              pointerEvents: "none", opacity: deckOpen ? 0 : 1, transition: `opacity .4s ${EASE}` }}>
              {t("‹ 滑到左边看功能")}
            </div>
          ) : (
            // 移动端：左缘没有 hover，给一个可见的功能菜单按钮
            <button onClick={() => setDeckOpen(true)} aria-label={t("打开功能菜单")}
              style={{ position: "absolute", left: 14, top: "50%", transform: "translateY(-50%)", zIndex: 7,
                pointerEvents: deckOpen ? "none" : "auto", opacity: deckOpen ? 0 : 1, transition: `opacity .3s ${EASE}`,
                width: 46, height: 46, borderRadius: 999, border: "1px solid rgba(255,200,140,.3)",
                background: "rgba(34,20,12,.6)", backdropFilter: "blur(14px)", WebkitBackdropFilter: "blur(14px)",
                color: "#e8d5bc", display: "flex", alignItems: "center", justifyContent: "center" }}>
              <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round"><path d="M4 7h16M4 12h16M4 17h16" /></svg>
            </button>
          )}
          <div onMouseEnter={hoverable ? () => setDeckOpen(true) : undefined} onClick={() => setDeckOpen(true)}
            style={{ position: "absolute", left: 0, top: 0, bottom: 0, width: hoverable ? 30 : 0,
              pointerEvents: hoverable ? "auto" : "none", cursor: "pointer" }} />
          <ModuleDeck open={deckOpen}
            onOpenDetail={(k: string) => { setDetail(k); setDeckOpen(false); }}
            onClose={() => setDeckOpen(false)} />
          <ModuleDetail moduleKey={detail} onClose={() => setDetail(null)} onAsk={(t: string) => setPendingAsk(t)} />
        </div>
      )}

      {/* 账户弹层：改密码 / 绑定飞书 */}
      {acctModal && (
        <div onClick={() => setAcctModal("")} style={{ position: "fixed", inset: 0, zIndex: 20, display: "flex", alignItems: "center", justifyContent: "center",
          padding: 20, pointerEvents: "auto", background: "rgba(8,5,3,0.6)", backdropFilter: "blur(8px)", WebkitBackdropFilter: "blur(8px)" }}>
          <div onClick={(e) => e.stopPropagation()} style={{ width: "min(360px,92vw)", boxSizing: "border-box", padding: "24px 24px 22px",
            background: "rgba(34,20,12,.96)", backdropFilter: "blur(20px)", WebkitBackdropFilter: "blur(20px)",
            border: "1px solid rgba(255,184,104,.25)", borderRadius: 20, color: "#f3e6d4" }}>
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 16 }}>
              <span style={{ fontSize: 16, fontWeight: 600 }}>{acctModal === "pw" ? t("修改密码") : t("绑定飞书")}</span>
              <span onClick={() => setAcctModal("")} style={{ cursor: "pointer", color: DIM, fontSize: 18 }}>✕</span>
            </div>
            {acctModal === "pw" ? (
              <>
                <input type="password" value={pwOld} onChange={(e) => setPwOld(e.target.value)} placeholder={t("原密码")}
                  style={{ width: "100%", boxSizing: "border-box", marginBottom: 10, padding: "11px 14px", borderRadius: 12, border: "1px solid rgba(255,200,140,.2)", background: "rgba(255,255,255,.06)", color: "#f3e6d4", fontSize: 14, outline: "none" }} />
                <input type="password" value={pwNew} onChange={(e) => setPwNew(e.target.value)} placeholder={t("新密码（至少 8 位·大小写/数字/符号四选三）")}
                  style={{ width: "100%", boxSizing: "border-box", marginBottom: 14, padding: "11px 14px", borderRadius: 12, border: "1px solid rgba(255,200,140,.2)", background: "rgba(255,255,255,.06)", color: "#f3e6d4", fontSize: 14, outline: "none" }} />
                <div onClick={doChangePw} style={{ cursor: "pointer", textAlign: "center", fontSize: 14, fontWeight: 600, color: "#3a1c08", background: "linear-gradient(135deg,#ffd9a0,#e88c4a)", borderRadius: 12, padding: "11px" }}>{t("确认修改")}</div>
              </>
            ) : (
              <>
                <div style={{ fontSize: 12.5, color: DIM, lineHeight: 1.7, marginBottom: 12 }}>{t("把下面的认领码发给任意一个飞书 AI 同事（私聊发「绑定 ")}{claim || t("认领码")}{t("」），即可把你的飞书身份和这个账号绑定，之后在飞书 @ 同事派活也认得你。")}</div>
                <div style={{ fontFamily: MONO, fontSize: 20, letterSpacing: 2, color: "#ffd9a0", textAlign: "center", background: "rgba(255,200,140,.1)", border: "1px solid rgba(255,200,140,.25)", borderRadius: 12, padding: "14px" }}>{claim || t("获取中…（需登录+后端）")}</div>
                {claim && <div onClick={() => { if (navigator.clipboard?.writeText) { navigator.clipboard.writeText(`绑定 ${claim}`).then(() => setAcctMsg(t("已复制「绑定 ") + claim + t("」"))).catch(() => setAcctMsg(t("复制失败，请手动输入：绑定 ") + claim)); } else { setAcctMsg(t("请手动输入：绑定 ") + claim); } }} style={{ cursor: "pointer", textAlign: "center", fontSize: 13, color: DIM, marginTop: 12 }}>{t("点此复制「绑定 ")}{claim}{t("」")}</div>}
              </>
            )}
            {acctMsg && <div style={{ fontSize: 12, color: "#e8b878", textAlign: "center", marginTop: 12 }}>{acctMsg}</div>}
          </div>
        </div>
      )}

      {/* 设置面板（替代原生 alert·统一深色风格·收纳 账户/外观/通用/通知/数据/服务器/帮助/关于） */}
      {settingsTab && (
        <SettingsPanel
          initialTab={settingsTab}
          account={acctName}
          isDesktop={isDesktop}
          onClose={() => setSettingsTab("")}
          onChangePw={() => { setAcctModal("pw"); setAcctMsg(""); }}
          onBindFeishu={openFeishu}
          onFeishuSetup={() => setFsSetupOpen(true)}
          onServerConfig={() => setNeedServer(true)}
          onLogout={logout}
          onClearChats={clearChats}
        />
      )}

      {fsSetupOpen && <FeishuSetup onClose={() => setFsSetupOpen(false)} />}


      <style>{`
        @keyframes hubIn { from { opacity: 0; transform: translateY(14px) } to { opacity: 1; transform: none } }
        @media (max-width: 720px) { .qk-online { display: none !important; } }
      `}</style>
    </div>
  );
}
