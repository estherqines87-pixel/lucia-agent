// 设置页「开放接口」——只老板。钥匙列表 / 新建（明文只显示这一次）/ 作废 / 轮换 / 改名 / 近 7 天用量 / 接口文档与示例。
// 后端 poc_pharma/open_api_admin.py。只被 2.0 外壳 LiquidApp 引用（与「同事性格」同一套卡片 / 行 / 按钮·由 LiquidApp 传
// 进来）；老版两壳拷贝不碰。读接口失败三态：404 = 需要升级服务端 / 其它 = LoadFail + 重试 / 读到才显示（读不到绝不显示
// 成「还没有钥匙」）。不用原生 prompt / confirm / alert：确认走 uiConfirm，输入都在页面里。
import { useEffect, useState } from "react";
import { openApi } from "./openApiApi";
import { api } from "./api";
import { getLang, t, td, tDemo, tf } from "./i18n";
import { uiConfirm } from "./confirm";
import { copyText } from "./copyText";
import { LoadFail, loadErrMsg } from "./panelState";

type Ui = { Section: any; Row2: any; Btn2: any; Badge: any; T: any; dark: boolean };
type KeyView = {
  key_id: string; masked: string; name: string; subject_uid: number; scopes: string[]; per_min: number; per_day: number;
  ip_allow: string[]; expires_at: string | null; state: "active" | "revoked" | "expired"; callbacks: boolean;
  last_used_at: string | null; created_at: string | null;
};

const STATE: Record<string, [string, string]> = { active: ["有效", "g"], revoked: ["已作废", "n"], expired: ["已过期", "w"] };
const ROLE: Record<string, string> = { boss: "老板", manager: "经理", sales: "销售", ops: "运营", default: "只读" };
const EXPIRE_OPTS: Array<[number, string]> = [[0, "不过期"], [30, "30 天"], [90, "90 天"], [180, "180 天"], [365, "365 天"]];

const DEMO = {
  available: true, enabled: true, callbacks_available: true, me: 1,
  scopes: [{ key: "ask", name: "问 AI 同事" }, { key: "kb.search", name: "知识库检索" }, { key: "approval.create", name: "建审批单" }],
  limits: { defaults: { per_min: 30, per_day: 2000 }, ranges: { per_min: [1, 600], per_day: [1, 200000] } },
  accounts: [{ user_id: 1, name: "老板", role: "boss" }, { user_id: 9, name: "接口专用账号", role: "sales" }],
  keys: [{ key_id: "demo12345678", masked: "lk_demo12345678_••••", name: "OA 对接", subject_uid: 9, scopes: ["ask", "kb.search"],
    per_min: 30, per_day: 2000, ip_allow: [], expires_at: null, state: "active", callbacks: true,
    last_used_at: "2026-11-16T09:12:00", created_at: "2026-11-10T10:00:00" }] as KeyView[],
};

const day = (s: string | null | undefined) => (s ? String(s).slice(0, 10) : "");
const errText = (e: any, dflt: string) => (e?.detail ? td(String(e.detail)) : t(dflt));

export default function OpenApiSection({ ui, demo, ping }: { ui: Ui; demo: boolean; ping: (m: string) => void }) {
  const { Section, Row2, Btn2, Badge, T, dark } = ui;
  const [data, setData] = useState<any>(demo ? tDemo(DEMO) : null);   // E5-3：演示数据跟界面语言（只查词典·真实数据不经过）
  const [usage, setUsage] = useState<any>(null);
  const [state, setState] = useState<"" | "old" | "err">("");
  const [errMsg, setErrMsg] = useState("");
  const [busy, setBusy] = useState(false);
  const [creating, setCreating] = useState(false);
  const [fresh, setFresh] = useState<{ key: string; hook_secret: string | null; name: string } | null>(null);
  const [rotating, setRotating] = useState<string>("");
  const [renaming, setRenaming] = useState<string>("");
  const [renameTxt, setRenameTxt] = useState("");
  const [docs, setDocs] = useState<any>(null);
  const [docsOpen, setDocsOpen] = useState(false);
  const [docsErr, setDocsErr] = useState("");
  // 新建表单
  const [fName, setFName] = useState("");
  const [fSubject, setFSubject] = useState<number>(0);
  const [fScopes, setFScopes] = useState<string[]>([]);
  const [fPerMin, setFPerMin] = useState("30");
  const [fPerDay, setFPerDay] = useState("2000");
  const [fIps, setFIps] = useState("");
  const [fExpire, setFExpire] = useState(0);

  const load = async () => {
    if (demo) { setData(tDemo(DEMO)); return; }
    try {
      const r: any = await openApi.overview();
      setData(r); setState(""); setErrMsg("");
      try { setUsage(await openApi.usage(7)); } catch { setUsage({ failed: true }); }
    } catch (e: any) {
      if (e?.status === 404) setState((await api.backendAtLeast("1.3.75")) ? "err" : "old");
      else setState("err");
      setErrMsg(loadErrMsg(e));
    }
  };
  useEffect(() => { void load(); }, [demo]);   // load 只依赖 demo

  const run = async (fn: () => Promise<any>, okMsg: string) => {
    if (busy) return;
    if (demo) { ping(t("演示模式 · 登录后可用")); return; }
    setBusy(true);
    try { await fn(); if (okMsg) ping(t(okMsg)); await load(); }
    catch (e: any) { ping(errText(e, "操作失败，请重试")); }
    finally { setBusy(false); }
  };

  const openDocs = async () => {
    setDocsOpen(!docsOpen);
    if (docs || demo) return;
    try { setDocs(await openApi.docs(getLang())); setDocsErr(""); }
    catch (e: any) { setDocsErr(loadErrMsg(e) || "x"); }
  };

  const accounts: any[] = (data?.accounts || []).filter((a: any) => a.role !== "boss" || a.user_id === data?.me);
  const scopes: any[] = data?.scopes || [];
  const nameOf = (uid: number) => {
    const a = (data?.accounts || []).find((x: any) => x.user_id === uid);
    return a ? `${a.name}（${t(ROLE[a.role] || "只读")}）` : `#${uid}`;
  };
  const sel = { height: 32, borderRadius: 8, border: `1px solid ${dark ? "rgba(255,255,255,.2)" : "#dcd8e6"}`, background: "transparent", color: T.body, padding: "0 10px", fontSize: 13 } as const;
  const mono = { fontFamily: "ui-monospace, SFMono-Regular, Menlo, monospace", fontSize: 12.5 } as const;

  const submit = () => {
    if (!fName.trim()) { ping(t("请给钥匙起个名字")); return; }
    if (!fScopes.length) { ping(t("请至少选一项能力")); return; }
    void run(async () => {
      const r: any = await openApi.create({
        name: fName.trim(), subject_uid: fSubject || data?.me, scopes: fScopes,
        per_min: Number(fPerMin) || undefined, per_day: Number(fPerDay) || undefined,
        ip_allow: fIps.split(/[\s,，;；]+/).filter(Boolean), expires_days: fExpire || null,
      });
      setFresh({ key: r.key, hook_secret: r.hook_secret || null, name: fName.trim() });
      setCreating(false); setFName(""); setFScopes([]); setFIps(""); setFExpire(0);
    }, "已新建钥匙");
  };

  const extra = data?.available && data?.enabled
    ? <span style={{ display: "flex", gap: 8 }}>
        <Btn2 onClick={() => void openDocs()}>{docsOpen ? t("收起文档") : t("接口文档")}</Btn2>
        <Btn2 primary onClick={() => { setCreating(!creating); setFSubject(data?.me || 0); }}>{creating ? t("取消") : t("新建钥匙")}</Btn2>
      </span> : null;

  return (
    <Section title={t("开放接口")} extra={extra}>
      <div style={{ fontSize: 12.5, color: T.ink3, padding: "0 0 8px", lineHeight: 1.6 }}>
        {t("企业自己的系统（OA、官网、内部系统）拿钥匙调用这套 Lucia：问 AI 同事、查知识库、识别单据、建审批单等。钥匙能做什么 = 勾选的能力 ∩ 它代表的账号本来的权限；受管制品一律不出价，审批只能由人批，按积分计费。")}
      </div>
      {state === "old" && <div style={{ fontSize: 13.5, color: T.ink3, padding: "8px 0" }}>{t("当前服务器版本暂不支持此功能，升级后即可使用")}</div>}
      {state === "err" && <LoadFail msg={errMsg} color={T.ink3} style={{ padding: "8px 0" }} onRetry={() => { setState(""); void load(); }} />}
      {!data && !state && <div style={{ fontSize: 13.5, color: T.ink3, padding: "8px 0" }}>{t("正在读取…")}</div>}
      {data && !data.available && <div style={{ fontSize: 13.5, color: T.ink3, padding: "8px 0" }}>{t("托管版暂未开放开放接口，私有化部署的 Lucia 可以使用")}</div>}
      {data && data.available && !data.enabled && (
        <div style={{ fontSize: 13.5, color: T.ink3, padding: "8px 0" }}>{t("开放接口没有打开（老板可在「员工与权限 → 权限开关」里打开）")}</div>
      )}

      {fresh && (
        <div role="alert" style={{ border: `1px solid ${dark ? "rgba(255,255,255,.2)" : "#e4dcf7"}`, background: dark ? "rgba(255,255,255,.04)" : "#faf8ff", borderRadius: 12, padding: "12px 14px", margin: "4px 0 10px" }}>
          <div style={{ fontSize: 13.5, fontWeight: 600 }}>{tf("新钥匙「{x}」——只显示这一次，请马上复制保存", { x: fresh.name })}</div>
          <div style={{ display: "flex", gap: 8, alignItems: "center", marginTop: 8, flexWrap: "wrap" }}>
            <code style={{ ...mono, wordBreak: "break-all", flex: "1 1 260px" }}>{fresh.key}</code>
            <Btn2 onClick={async () => ping((await copyText(fresh.key)) ? t("已复制") : t("复制失败，请手动选中复制"))}>{t("复制钥匙")}</Btn2>
          </div>
          {fresh.hook_secret ? (
            <div style={{ display: "flex", gap: 8, alignItems: "center", marginTop: 8, flexWrap: "wrap" }}>
              <span style={{ fontSize: 12.5, color: T.ink3 }}>{t("回调签名密钥")}</span>
              <code style={{ ...mono, wordBreak: "break-all", flex: "1 1 220px" }}>{fresh.hook_secret}</code>
              <Btn2 onClick={async () => ping((await copyText(String(fresh.hook_secret))) ? t("已复制") : t("复制失败，请手动选中复制"))}>{t("复制")}</Btn2>
            </div>
          ) : <div style={{ fontSize: 12.5, color: T.ink3, marginTop: 8 }}>{t("这台服务器没配加密钥匙，这把钥匙暂时不能用回调（可以查任务结果）")}</div>}
          <div style={{ display: "flex", justifyContent: "flex-end", marginTop: 8 }}><Btn2 onClick={() => setFresh(null)}>{t("我已保存")}</Btn2></div>
        </div>
      )}

      {data?.available && data?.enabled && creating && (
        <div style={{ display: "flex", flexDirection: "column", gap: 10, padding: "6px 0 12px", borderBottom: T.rowLine }}>
          <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center" }}>
            <input value={fName} maxLength={30} onChange={(e) => setFName(e.target.value)} placeholder={t("钥匙名字，例如：OA 对接")} aria-label={t("钥匙名字")} style={{ ...sel, flex: "1 1 200px", minWidth: 0 }} />
            <select value={fSubject} onChange={(e) => setFSubject(Number(e.target.value))} style={sel} aria-label={t("代表哪个账号")}>
              {accounts.map((a: any) => <option key={a.user_id} value={a.user_id}>{a.user_id === data?.me ? t("我自己（老板）") : `${a.name}（${t(ROLE[a.role] || "只读")}）`}</option>)}
            </select>
          </div>
          <div style={{ fontSize: 12, color: T.ink3 }}>{t("建议单独建一个接口专用账号并只给它需要的权限；老板本人的钥匙不能建审批单（免得自己批自己）")}</div>
          <div style={{ display: "flex", gap: 12, flexWrap: "wrap" }}>
            {scopes.map((s: any) => (
              <label key={s.key} title={td(s.desc || "")} style={{ display: "flex", alignItems: "center", gap: 5, fontSize: 13, cursor: "pointer" }}>
                <input type="checkbox" checked={fScopes.includes(s.key)}
                  onChange={(e) => setFScopes(e.target.checked ? [...fScopes, s.key] : fScopes.filter((x) => x !== s.key))} />
                {td(s.name)}
              </label>
            ))}
          </div>
          <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center", fontSize: 13 }}>
            <span>{t("每分钟上限")}</span><input value={fPerMin} onChange={(e) => setFPerMin(e.target.value.replace(/\D/g, ""))} aria-label={t("每分钟上限")} style={{ ...sel, width: 80 }} />
            <span>{t("每天上限")}</span><input value={fPerDay} onChange={(e) => setFPerDay(e.target.value.replace(/\D/g, ""))} aria-label={t("每天上限")} style={{ ...sel, width: 100 }} />
            <span>{t("到期")}</span>
            <select value={fExpire} onChange={(e) => setFExpire(Number(e.target.value))} style={sel} aria-label={t("到期")}>
              {EXPIRE_OPTS.map(([v, l]) => <option key={v} value={v}>{t(l)}</option>)}
            </select>
          </div>
          <textarea value={fIps} onChange={(e) => setFIps(e.target.value)} rows={2} placeholder={t("IP 白名单（可选·每行一个 IP 或网段·不填 = 不限）")} aria-label={t("IP 白名单")}
            style={{ ...sel, height: "auto", padding: "6px 10px", fontFamily: "inherit", resize: "vertical" }} />
          <div style={{ display: "flex", gap: 8, justifyContent: "flex-end" }}>
            <Btn2 onClick={() => setCreating(false)}>{t("取消")}</Btn2>
            <Btn2 primary onClick={submit}>{t("新建")}</Btn2>
          </div>
        </div>
      )}

      {data?.available && (data?.keys || []).length === 0 && data?.enabled && !creating && (
        <div style={{ fontSize: 13.5, color: T.ink3, padding: "8px 0" }}>{t("还没有钥匙，点「新建钥匙」开始")}</div>
      )}
      {(data?.keys || []).map((k: KeyView, i: number) => {
        const u = usage?.keys?.[k.key_id];
        const st = STATE[k.state] || STATE.active;
        return (
          <Row2 key={k.key_id} i={i}>
            <div style={{ flex: 1, minWidth: 0 }}>
              <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                {renaming === k.key_id ? (
                  <>
                    <input value={renameTxt} maxLength={30} onChange={(e) => setRenameTxt(e.target.value)} aria-label={t("改名")} style={{ ...sel, width: 180 }} />
                    <Btn2 primary onClick={() => { if (renameTxt.trim()) void run(async () => { await openApi.rename(k.key_id, renameTxt.trim()); setRenaming(""); }, "已改名"); }}>{t("保存")}</Btn2>
                    <Btn2 onClick={() => setRenaming("")}>{t("取消")}</Btn2>
                  </>
                ) : <span style={{ fontSize: 14, fontWeight: 600 }}>{k.name}</span>}
                <Badge c={st[1]}>{t(st[0])}</Badge>
                <code style={{ ...mono, color: T.ink3 }}>{k.masked}</code>
              </div>
              <div style={{ fontSize: 12, color: T.ink3, marginTop: 3, lineHeight: 1.6 }}>
                {tf("代表：{x}", { x: nameOf(k.subject_uid) })} · {k.scopes.map((s) => td(scopes.find((x: any) => x.key === s)?.name || s)).join("、")}
                {" · "}{tf("每分钟 {n} 次", { n: k.per_min })} · {tf("每天 {n} 次", { n: k.per_day })}
                {k.expires_at ? <> · {tf("到期 {x}", { x: day(k.expires_at) })}</> : null}
                {k.ip_allow.length ? <> · {tf("IP 白名单 {n} 个", { n: k.ip_allow.length })}</> : null}
                {k.last_used_at ? <> · {tf("最近使用 {x}", { x: day(k.last_used_at) })}</> : null}
              </div>
              {usage?.failed && <div style={{ fontSize: 12, color: T.ink3, marginTop: 2 }}>{t("用量暂时统计不到")}</div>}
              {u && <div style={{ fontSize: 12, color: T.ink3, marginTop: 2 }}>
                {tf("近 7 天调用 {n} 次", { n: u.calls })}{u.errors ? ` · ${tf("失败 {n} 次", { n: u.errors })}` : ""}
                {` · ${u.points == null ? t("积分暂时统计不到") : tf("约用 {n} 积分", { n: u.points })}`}
              </div>}
              {rotating === k.key_id && (
                <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center", marginTop: 8 }}>
                  <span style={{ fontSize: 12.5 }}>{t("换一把新钥匙（设置照旧），旧钥匙：")}</span>
                  <Btn2 onClick={() => void run(async () => { const r: any = await openApi.rotate(k.key_id, 0); setFresh({ key: r.key, hook_secret: r.hook_secret || null, name: k.name }); setRotating(""); }, "已换新钥匙")}>{t("立刻作废")}</Btn2>
                  <Btn2 onClick={() => void run(async () => { const r: any = await openApi.rotate(k.key_id, 24); setFresh({ key: r.key, hook_secret: r.hook_secret || null, name: k.name }); setRotating(""); }, "已换新钥匙")}>{t("再用 24 小时")}</Btn2>
                  <Btn2 onClick={() => setRotating("")}>{t("取消")}</Btn2>
                </div>
              )}
            </div>
            {k.state === "active" && <>
              <Btn2 onClick={() => { setRenaming(k.key_id); setRenameTxt(k.name); }}>{t("改名")}</Btn2>
              {data?.enabled && <Btn2 onClick={() => setRotating(rotating === k.key_id ? "" : k.key_id)}>{t("轮换")}</Btn2>}
              <Btn2 onClick={async () => {
                if (await uiConfirm(tf("作废钥匙「{x}」？之后用它调用一律拒绝，不能恢复。", { x: k.name }))) void run(() => openApi.revoke(k.key_id), "已作废");
              }}>{t("作废")}</Btn2>
            </>}
          </Row2>
        );
      })}

      {docsOpen && (
        <div style={{ borderTop: T.rowLine, marginTop: 8, paddingTop: 10 }}>
          {docsErr && <LoadFail msg={docsErr === "x" ? "" : docsErr} color={T.ink3} onRetry={() => { setDocsErr(""); setDocs(null); setDocsOpen(false); void openDocs(); }} />}
          {!docs && !docsErr && !demo && <div style={{ fontSize: 13.5, color: T.ink3 }}>{t("正在读取…")}</div>}
          {demo && <div style={{ fontSize: 13.5, color: T.ink3 }}>{t("演示模式 · 登录后可用")}</div>}
          {docs && <>
            <div style={{ fontSize: 12.5, color: T.ink3, marginBottom: 6 }}>{t("每次请求带请求头")} <code style={mono}>{docs.auth}</code></div>
            {(docs.endpoints || []).map((e: any) => (
              <div key={e.method + e.path} style={{ display: "flex", gap: 10, fontSize: 12.5, padding: "4px 0", flexWrap: "wrap" }}>
                <code style={{ ...mono, minWidth: 210 }}>{e.method} {e.path}</code>
                <span style={{ flex: "1 1 240px", minWidth: 0 }}>{e.desc}</span>
                <span style={{ color: T.ink3 }}>{e.billing}</span>
              </div>
            ))}
            <div style={{ fontSize: 13, fontWeight: 600, margin: "10px 0 4px" }}>{t("错误码")}</div>
            {(docs.errors || []).map((e: any) => (
              <div key={e.status} style={{ display: "flex", gap: 10, fontSize: 12.5, padding: "2px 0", flexWrap: "wrap" }}>
                <code style={{ ...mono, minWidth: 40 }}>{e.status}</code><code style={{ ...mono, color: T.ink3 }}>{e.codes}</code><span>{e.desc}</span>
              </div>
            ))}
            {(["curl", "python", "verify_callback"] as const).map((k) => (
              <div key={k} style={{ marginTop: 10 }}>
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                  <span style={{ fontSize: 13, fontWeight: 600 }}>{k === "curl" ? "curl" : k === "python" ? "Python" : t("校验回调签名（Python）")}</span>
                  <Btn2 onClick={async () => ping((await copyText(String(docs.examples?.[k] || ""))) ? t("已复制") : t("复制失败，请手动选中复制"))}>{t("复制")}</Btn2>
                </div>
                <pre style={{ ...mono, whiteSpace: "pre-wrap", wordBreak: "break-all", background: dark ? "rgba(255,255,255,.04)" : "#f6f5f9", borderRadius: 10, padding: "10px 12px", margin: "6px 0 0" }}>{docs.examples?.[k]}</pre>
              </div>
            ))}
          </>}
        </div>
      )}
    </Section>
  );
}
