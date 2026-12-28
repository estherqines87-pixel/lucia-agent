// ============================================================
// 登录 / 注册面板（Cannabis Lab：柔和磨砂玻璃 + 药丸输入(左圆图标) + 深色圆箭头按钮 + 大留白）结合金粒子：卡片=暖白磨砂
// 半透 → 透出金粒子成暖金柔光(呼应参考暖调)；亮底+亮点=低对比，点点自然柔和。深字 + 深色圆形箭头提交按钮点睛。纯 CSS，
// 可独立自验（?authpreview）。
// ============================================================
import { useCommunity } from "./edition";
import { useEffect, useRef, useState } from "react";
import { api, setToken, hasBackend, pwProblem } from "./api";
import { t, td, useLang } from "./i18n";

const INK = "#2b241d", INK2 = "rgba(43,36,29,0.62)", INK3 = "rgba(43,36,29,0.42)";
const PILL = "rgba(255,255,255,0.5)", ICONBG = "rgba(255,255,255,0.8)", BTN = "#221b15";
const SERIF = "'Fraunces', serif", SANS = "'Hanken Grotesk', sans-serif", MONO = "'IBM Plex Mono', monospace";
const EASE = "cubic-bezier(.16,1,.3,1)";

function Icon({ name }: { name: string }) {
  const common = { width: 17, height: 17, viewBox: "0 0 24 24", fill: "none",
    stroke: "currentColor", strokeWidth: 1.7, strokeLinecap: "round" as const, strokeLinejoin: "round" as const };
  if (name === "mail") return <svg {...common}><rect x="3" y="5" width="18" height="14" rx="2.5" /><path d="M3.5 7.5l8.5 5.5 8.5-5.5" /></svg>;
  if (name === "lock") return <svg {...common}><rect x="4.5" y="10.5" width="15" height="10.5" rx="2.5" /><path d="M8 10.5V7a4 4 0 0 1 8 0v3.5" /></svg>;
  if (name === "user") return <svg {...common}><circle cx="12" cy="8" r="4" /><path d="M4.5 20.5a7.5 7.5 0 0 1 15 0" /></svg>;
  if (name === "phone") return <svg {...common}><rect x="6.5" y="2.5" width="11" height="19" rx="3" /><line x1="10.5" y1="18.5" x2="13.5" y2="18.5" /></svg>;
  if (name === "building") return <svg {...common}><rect x="4.5" y="3" width="15" height="18" rx="1.5" /><path d="M9 7h1.5M13.5 7H15M9 11h1.5M13.5 11H15M9 15h1.5M13.5 15H15" /></svg>;
  if (name === "key") return <svg {...common}><circle cx="8" cy="8" r="4.5" /><path d="M11 11l8 8M16 16l2-2M19 19l1.5-1.5" /></svg>;
  return null;
}

// ── 药丸输入（左圆图标 + 透明输入 + 可选右槽）──
function Field({ icon, type = "text", placeholder, value, onChange, autoFocus, right, onSubmit, autoComplete, name }: any) {
  useLang();
  const [f, setF] = useState(false);
  const [show, setShow] = useState(false);   // 密码显隐（眼睛按钮）
  const [caps, setCaps] = useState(false);   // 大写锁定提示（不知道大小写）
  const isPw = type === "password";
  const effType = isPw && show ? "text" : type;
  const chkCaps = (e: any) => { try { setCaps(!!e.getModifierState?.("CapsLock")); } catch { /* ignore */ } };
  return (
    <>
      <div style={{
        display: "flex", alignItems: "center", gap: 11, marginBottom: caps && isPw ? 4 : 13, padding: 6,
        background: f ? "rgba(255,255,255,0.62)" : PILL, borderRadius: 999,
        boxShadow: f ? "0 0 0 1.5px rgba(43,36,29,0.18)" : "inset 0 1px 0 rgba(255,255,255,0.5)",
        transition: `all .25s ${EASE}`,
      }}>
        <div style={{ flex: "0 0 auto", width: 34, height: 34, borderRadius: 999, background: ICONBG,
          display: "flex", alignItems: "center", justifyContent: "center", color: INK }}>
          <Icon name={icon} />
        </div>
        <input
          className="auth-field" type={effType} placeholder={placeholder} value={value || ""} onChange={onChange} autoFocus={autoFocus}
          autoComplete={autoComplete} name={name}
          onFocus={(e) => { setF(true); chkCaps(e); }} onBlur={() => { setF(false); setCaps(false); }}
          onKeyDown={(e) => { chkCaps(e); if (e.key === "Enter" && !(e.nativeEvent as any).isComposing && (e.nativeEvent as any).keyCode !== 229 && onSubmit) onSubmit(); }}
          onKeyUp={chkCaps}
          style={{ flex: 1, minWidth: 0, background: "transparent", border: "none", outline: "none",
            color: INK, fontSize: 14.5, fontFamily: SANS }}
        />
        {isPw && (
          <button type="button" tabIndex={-1} onClick={() => setShow((s) => !s)} aria-label={show ? t("隐藏密码") : t("显示密码")}
            style={{ flex: "0 0 auto", width: 30, height: 30, borderRadius: 999, border: "none", background: "transparent",
              cursor: "pointer", color: INK3, fontSize: 15, display: "flex", alignItems: "center", justifyContent: "center" }}>
            {show ? "🙈" : "👁"}
          </button>
        )}
        {right}
      </div>
      {isPw && caps && <div style={{ fontSize: 11, color: "#c26a2a", margin: "-2px 0 9px 10px" }}>{t("⚠ 大写锁定（Caps Lock）已开启——注意密码大小写")}</div>}
    </>
  );
}

// 验证码行：发码按钮带 60s 冷却倒计时；开发模式回显的 dev_code 自动填入
function CodeRow({ account, purpose, value, onChange }: any) {
  useLang();
  const [cd, setCd] = useState(0);
  const [tip, setTip] = useState("");
  useEffect(() => { if (cd <= 0) return; const timer = setTimeout(() => setCd((c) => c - 1), 1000); return () => clearTimeout(timer); }, [cd]);
  const send = async () => {
    if (cd > 0) return;
    if (!hasBackend()) { setTip(t("演示模式 · 接后端后真实发码")); return; }
    if (!account || !account.trim()) { setTip(t("请先填手机号 / 邮箱")); return; }
    setCd(60); setTip("");
    try {
      const r = await api.sendCode(account.trim(), purpose);
      if (r?.dev_code) { onChange({ target: { value: String(r.dev_code) } }); setTip(t("开发模式已自动填入")); }
      else setTip(t("验证码已发送，请查收"));
    } catch { setTip(t("发送失败，请检查账号")); setCd(0); }
  };
  return (
    <>
      <Field icon="key" placeholder={t("验证码（如系统提示需要）")} value={value} onChange={onChange}
        right={<button onClick={send} disabled={cd > 0} style={{ ...forgotPill, opacity: cd > 0 ? 0.5 : 1, cursor: cd > 0 ? "default" : "pointer" }}>{cd > 0 ? `${cd}s` : t("发码")}</button>} />
      {tip && <div style={{ fontSize: 11, color: INK3, margin: "-7px 0 9px 8px" }}>{tip}</div>}
    </>
  );
}

// 右下深色圆形箭头提交
function ArrowBtn({ onClick, busy }: any) {
  useLang();
  const [h, setH] = useState(false);
  return (
    <button onClick={busy ? undefined : onClick} disabled={busy} onMouseEnter={() => setH(true)} onMouseLeave={() => setH(false)} style={{
      width: 56, height: 56, borderRadius: 999, border: "none", cursor: busy ? "default" : "pointer", color: "#fff",
      background: BTN, display: "flex", alignItems: "center", justifyContent: "center", opacity: busy ? 0.7 : 1,
      boxShadow: h && !busy ? "0 10px 26px rgba(0,0,0,.35)" : "0 6px 18px rgba(0,0,0,.28)",
      transform: h && !busy ? "translateY(-2px)" : "none", transition: `all .2s ${EASE}`,
    }}>
      {busy ? (
        <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.4" strokeLinecap="round">
          <path d="M12 3a9 9 0 1 0 9 9" style={{ transformOrigin: "center", animation: `authSpin .8s linear infinite` }} />
        </svg>
      ) : (
        <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
          <path d="M5 12h14M13 6l6 6-6 6" />
        </svg>
      )}
    </button>
  );
}

function TopSwitch({ label, onClick }: any) {
  useLang();
  return <span onClick={onClick} style={{ fontSize: 13, color: INK2, cursor: "pointer", fontWeight: 500 }}>{label}</span>;
}

// 记住账号密码（像苹果自动填充）：老板私人机器便利。账号常记；密码勾选才记（弱混淆·非强加密，私有部署本机场景可接受）。
// 字段另挂 autoComplete，浏览器/Electron 原生密码管理器一并接管。
const _REM_KEY = "qk_login_remember";
function _loadRemember(): { account?: string; password?: string; on?: boolean } {
  try {
    const s = localStorage.getItem(_REM_KEY); if (!s) return {};
    const o = JSON.parse(s);
    return { account: o.a || "", password: o.p ? decodeURIComponent(escape(atob(o.p))) : "", on: !!o.on };
  } catch { return {}; }
}
function _saveRemember(on: boolean, account: string, password: string): void {
  try {
    if (!on) { localStorage.setItem(_REM_KEY, JSON.stringify({ on: false, a: account || "" })); return; }
    localStorage.setItem(_REM_KEY, JSON.stringify({ on: true, a: account || "",
      p: password ? btoa(unescape(encodeURIComponent(password))) : "" }));
  } catch { /* 隐私模式/无 storage */ }
}
/** 只在**取消勾选**时清（实测反馈：登出也清=下次照样手输，"记住密码"名存实亡。登出保留记住的凭据——和苹果/浏览器口径一致：
 *  退出网站不等于删保存的密码。不想留在别人机器上 → 取消勾选即清；勾选文案已标明「本机」。 */
export function clearRemembered(): void {
  try { localStorage.removeItem(_REM_KEY); } catch { /* ignore */ }
}
/** 改密成功后同步更新记住的密码——否则存着旧密码，自动填必然登录失败（另一种"摆设"）。 */
export function updateRememberedPassword(newPassword: string): void {
  try {
    const o = _loadRemember();
    if (o.on) _saveRemember(true, o.account || "", newPassword);
  } catch { /* ignore */ }
}

export default function AuthPanel({ onLogin, onRegister }: any = {}) {
  useLang();
  const [tab, setTab] = useState<"login" | "register" | "forgot">("login");
  const [regMode, setRegMode] = useState<"create" | "join">("create");
  const community = useCommunity();   // 社区版不用注册邀请码
  const _rem0 = _loadRemember();
  const [f, setF] = useState<any>({ account: _rem0.account || "", password: _rem0.on ? (_rem0.password || "") : "" });
  const [remember, setRemember] = useState<boolean>(!!_rem0.on);
  const [msg, setMsg] = useState("");
  const [busy, setBusy] = useState(false);
  const set = (k: string) => (e: any) => setF((s: any) => ({ ...s, [k]: e.target.value }));

  // 全角密码提示：中文输入法把 ! 打成 ！ 是真实客户踩过的坑——登录失败时点破
  const fwHint = () => (/[\uFF01-\uFF5E\u3000]/.test(f.password || "") ? t("密码里疑似有全角字符（中文输入法的 ！＠＃）——请切到英文输入法重试") : "");

  // 登录：配了后端→真登录拿 token；没配后端→演示直接进
  const [tfa, setTfa] = useState(false);   // 二次验证第二步：428 + X-QK-2FA → 多一格输 6 位码/恢复码
  const doLogin = async () => {
    if (!hasBackend()) { onLogin?.(f); return; }
    setMsg(""); setBusy(true);
    try {
      const r = await api.login((f.account || "").trim(), f.password || "", tfa ? String(f.otp || "").trim() : "");
      if (r?.token) {
        _saveRemember(remember, (f.account || "").trim(), f.password || "");   // 登录成功才记
        setToken(r.token); setTfa(false); onLogin?.({ ...f, user: r.user });
      }
      else setMsg(fwHint() || t("账号或密码错误"));
    } catch (e: any) {
      // 错误分类回移——断网/限频绝不再冒充密码错
      const st0 = e?.status;
      if (st0 === 428 && e?.twofa) setTfa(true);
      setMsg(!st0 ? t("连不上服务器——是网络或地址问题，不是密码错，请检查网络后重试")
        : st0 === 428 && e?.twofa ? (e?.detail ? t(e.detail) : t("请输入验证器 App 里的 6 位验证码（或一个恢复码）"))
        : st0 === 428 ? (e?.detail ? t(e.detail) : t("新设备登录需要确认，请在受信任的设备上允许后再次登录"))
        : st0 === 423 ? t("系统已临时锁定，请联系老板。")   // 紧急锁定期间员工登录（不能显示成密码错）
        : st0 === 403 ? t("企业未开通或已停用，请联系厂商")
        : st0 === 429 ? t("尝试太频繁，请稍等一分钟再试")
        : (fwHint() || t("账号或密码错误，请重试")));
    } finally { setBusy(false); }
  };

  // 注册：配了后端→真建企业/凭码加入；没配→演示提示
  const doRegister = async () => {
    if (!hasBackend()) {
      onRegister?.({ ...f, mode: regMode });
      setMsg(regMode === "create" ? t("演示 · 真实建企业 / 发码将在接入后端后生效") : t("演示 · 凭码加入后由老板审批，接入后端后生效"));
      return;
    }
    const pp = pwProblem(f.password || ""); if (pp) { setMsg(pp); return; }
    setMsg(""); setBusy(true);
    try {
      if (regMode === "create") {
        const r = await api.registerEnterprise({ enterprise_name: f.company, account: (f.phone || "").trim(), password: f.password, name: f.name, signup_code: (f.signup || "").trim(), code: (f.code || "").trim() });
        setMsg((r?.invite_code ? `${t("企业已创建！邀请码：")}${r.invite_code}${t("（发给员工加入）")}` : t("创建成功，请登录")) + (r?.trial_note ? ` · ${td(String(r.trial_note))}` : ""));   // 自助开通时说清楚能直接登录
      } else {
        await api.registerEmployee({ invite_code: (f.invite || "").trim(), account: (f.phone || "").trim(), password: f.password, name: f.name, position: f.position || "", id_card: f.idcard || "", code: (f.code || "").trim() });
        setMsg(t("提交成功，等待老板审批激活"));
      }
    } catch (e: any) {
      setMsg(e?.detail || (e?.status === 409 ? t("该账号已注册") : t("提交失败，请检查信息后重试")));
    } finally { setBusy(false); }
  };

  // 忘记密码：发验证码 → 凭码设新密码（没配后端则演示提示）
  const sendCdRef = useRef(0);   // 忘记密码发码补 60s 冷却（注册 tab 有、这里漏了=可连点刷码）
  const doSendCode = async () => {
    if (!hasBackend()) { setMsg(t("演示 · 接入后端后会真实发送验证码")); return; }
    const now = Date.now();
    if (now - sendCdRef.current < 60000) { setMsg(t("验证码已发送，请稍候再重发")); return; }
    sendCdRef.current = now;
    try { const r = await api.sendCode((f.account || "").trim(), "reset"); setMsg(r?.dev_code ? `${t("验证码已发送（开发模式：")}${r.dev_code}${t("）")}` : t("验证码已发送，请查收")); }
    catch { sendCdRef.current = 0; setMsg(t("发送失败，请检查账号是否正确")); }
  };
  const doReset = async () => {
    if (!hasBackend()) { setMsg(t("演示 · 接入后端后可重置密码")); return; }
    const pp = pwProblem(f.password || ""); if (pp) { setMsg(pp); return; }
    setMsg(""); setBusy(true);
    try { await api.resetPassword((f.account || "").trim(), (f.code || "").trim(), f.password || ""); setMsg(t("密码已重置，请用新密码登录")); setTab("login"); }
    catch (e: any) { setMsg(e?.status === 400 ? t("验证码错误或已过期") : t("重置失败，请重试")); }
    finally { setBusy(false); }
  };

  return (
    <div style={{
      width: "min(392px, 92vw)", boxSizing: "border-box", padding: "28px 28px 24px",
      // 暖白磨砂半透：透金粒子成暖金柔光、亮底压点
      background: "rgba(244,238,230,0.5)",
      backdropFilter: "blur(30px) saturate(1.3)", WebkitBackdropFilter: "blur(30px) saturate(1.3)",
      border: "1px solid rgba(255,255,255,0.5)", borderRadius: 28,
      boxShadow: "0 30px 80px rgba(0,0,0,.5), inset 0 1px 0 rgba(255,255,255,0.6)",
    }}>
      <style>{`.auth-field::placeholder{color:rgba(43,36,29,0.42)} @keyframes authSpin{to{transform:rotate(360deg)}}`}</style>

      {/* 顶行：品牌 + 切换 */}
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 20 }}>
        <span style={{ fontFamily: SERIF, fontSize: 17, fontWeight: 600, letterSpacing: 4, color: INK }}>{t("Lucia")}</span>
        {tab === "login"
          ? <TopSwitch label={t("注册")} onClick={() => { setTab("register"); setMsg(""); }} />
          : <TopSwitch label={t("登录")} onClick={() => { setTab("login"); setMsg(""); }} />}
      </div>

      {/* 大标题 */}
      <div style={{ fontSize: 30, fontWeight: 700, color: INK, letterSpacing: 0.5, marginBottom: 22 }}>
        {tab === "login" ? t("登录") : tab === "forgot" ? t("找回密码") : t("注册")}
      </div>

      {tab === "login" ? (
        <>
          <Field icon="mail" placeholder={t("手机号 / 邮箱")} value={f.account} onChange={set("account")} autoFocus
            autoComplete="username" name="username" />
          <Field icon="lock" type="password" placeholder={t("密码")} value={f.password} onChange={set("password")} onSubmit={doLogin}
            autoComplete="current-password" name="password"
            right={<button onClick={() => { setTab("forgot"); setMsg(""); }} style={forgotPill}>{t("忘记")}</button>} />
          {tfa && (   /* 二次验证第二步 */
            <Field icon="key" placeholder={t("验证器 6 位验证码 / 恢复码")} value={f.otp} onChange={set("otp")} onSubmit={doLogin} autoFocus
              autoComplete="one-time-code" name="otp" />
          )}
          <div onClick={() => setRemember((v) => { if (v) clearRemembered(); return !v; })} style={{ display: "flex", alignItems: "center", gap: 8, cursor: "pointer", margin: "2px 0 4px 8px" }}>
            <span style={{ width: 17, height: 17, borderRadius: 5, border: `1.5px solid ${remember ? "#c98940" : INK3}`,
              background: remember ? "#c98940" : "transparent", color: "#fff", fontSize: 12, lineHeight: "15px", textAlign: "center", flexShrink: 0 }}>{remember ? "✓" : ""}</span>
            <span style={{ fontSize: 12.5, color: INK2 }}>{t("记住账号密码（本机·下次自动填）")}</span>
          </div>
          <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", marginTop: 14 }}>
            <span style={{ fontSize: 11.5, color: INK3, lineHeight: 1.5, maxWidth: 210 }}>
              {t("登录即代表同意服务条款与隐私政策")}
            </span>
            <ArrowBtn onClick={doLogin} busy={busy} />
          </div>
        </>
      ) : tab === "forgot" ? (
        <>
          <Field icon="mail" placeholder={t("注册手机号 / 邮箱")} value={f.account} onChange={set("account")} autoFocus />
          <Field icon="key" placeholder={t("验证码")} value={f.code} onChange={set("code")}
            right={<button onClick={doSendCode} style={forgotPill}>{t("发码")}</button>} />
          <Field icon="lock" type="password" placeholder={t("设置新密码")} value={f.password} onChange={set("password")} onSubmit={doReset} />
          <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", marginTop: 16 }}>
            <span style={{ fontSize: 11.5, color: INK3, lineHeight: 1.5, maxWidth: 210 }}>{t("用注册手机/邮箱收验证码、设新密码")}</span>
            <ArrowBtn onClick={doReset} busy={busy} />
          </div>
        </>
      ) : (
        <>
          {/* 子切换：创建企业 / 凭码加入 */}
          <div style={{ display: "flex", gap: 18, marginBottom: 16 }}>
            {[{ k: "create", t: "创建企业" }, { k: "join", t: "凭码加入" }].map((o) => (
              <span key={o.k} onClick={() => setRegMode(o.k as any)} style={{
                fontSize: 13, cursor: "pointer", paddingBottom: 5,
                color: regMode === o.k ? INK : INK3, fontWeight: regMode === o.k ? 600 : 400,
                borderBottom: `1.5px solid ${regMode === o.k ? INK : "transparent"}`,
              }}>{t(o.t)}</span>
            ))}
          </div>
          {regMode === "create"
            ? <>
                <Field icon="building" placeholder={t("企业名称")} value={f.company} onChange={set("company")} autoFocus />
                {!community && <Field icon="key" placeholder={t("注册邀请码（向 Lucia 申请）")} value={f.signup} onChange={set("signup")} />}
              </>
            : <Field icon="key" placeholder={t("企业邀请码")} value={f.invite} onChange={set("invite")} autoFocus />}
          <Field icon="user" placeholder={t("你的姓名")} value={f.name} onChange={set("name")} />
          {regMode === "join" && <>
            <Field icon="building" placeholder={t("职位（如：销售 / 经理）")} value={f.position} onChange={set("position")} />
            <Field icon="key" placeholder={t("身份证号（18 位实名，仅脱敏存储）")} value={f.idcard} onChange={set("idcard")} />
          </>}
          <Field icon="phone" placeholder={t("手机号")} value={f.phone} onChange={set("phone")} />
          <Field icon="lock" type="password" placeholder={t("设置密码")} value={f.password} onChange={set("password")} />
          <CodeRow account={f.phone} purpose="register" value={f.code || ""} onChange={set("code")} />
          <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", marginTop: 16 }}>
            <span style={{ fontSize: 11.5, color: INK3, lineHeight: 1.5, maxWidth: 210 }}>
              {regMode === "create" ? t("创建后获得企业邀请码") : t("提交后由老板审批激活")}
            </span>
            <ArrowBtn onClick={doRegister} busy={busy} />
          </div>
        </>
      )}

      {msg && <div style={{ marginTop: 16, fontSize: 11.5, color: INK2, textAlign: "center", lineHeight: 1.6 }}>{msg}</div>}
    </div>
  );
}

const forgotPill: any = {
  flex: "0 0 auto", background: "rgba(255,255,255,0.85)", border: "none", borderRadius: 999,
  padding: "8px 14px", marginRight: 4, color: INK, fontSize: 12.5, fontFamily: SANS, cursor: "pointer",
};
