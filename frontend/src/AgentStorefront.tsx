// 设置页「AI 买家前台」（a16z B2A）——老板专属。别人的 AI 助手来查公开商品、留询盘、预约、问一般问题。老板在这里：打开 /
// 关闭（总开关 FF_AGENT_STOREFRONT·出厂关）、选哪些商品和字段对外公开、开不开三项能力与匿名访问、每日预算、发 / 停用访
// 问钥匙、看最近调用记录。受管制品勾上了也永远不带价格（后端代码兜底·这里只是标出来）。后端
// poc_pharma/agent_storefront_api.py（shared/agent_storefront）。只被 2.0 外壳 LiquidApp 引用；外观照设置页同一套卡片 /
// 行 / 按钮（由 LiquidApp 传进来）。读接口失败三态：404＝需要升级服务端 / 其它＝LoadFail / 读到才显示。
import { useEffect, useState } from "react";
import { api } from "./api";
import { t, td, tDemo, tf } from "./i18n";
import { uiConfirm } from "./confirm";
import { copyText } from "./copyText";
import { LoadFail, loadErrMsg } from "./panelState";

type Ui = { Section: any; Row2: any; Btn2: any; Badge: any; GToggle: any; T: any; dark: boolean };

const FLAG = "FF_AGENT_STOREFRONT";
export const SF_FIELDS: Record<string, string> = {
  category: "品类", spec: "规格", unit: "单位", brand: "品牌", manufacturer: "生产商", description: "介绍",
  stock: "有没有货（不给数量）", price: "零售参考价",
};
export const SF_OPS: Record<string, string> = {
  info: "看前台说明", catalog: "查商品", slots: "查可约时段", book: "预约", inquiry: "提交询盘", ask: "问一般问题",
  status: "查进度", mcp: "接入握手", other: "其它",
};
const statusText = (s: number) => (s < 300 ? "成功" : s === 401 ? "钥匙不对" : s === 429 ? "被限速 / 名额用完" : s === 404 ? "没开放" : s < 500 ? "请求有误" : "暂时不可用");

const DEMO = {
  managed: false, enabled: true,
  config: { products: ["P00001"], fields: ["category", "spec", "price"], anonymous: true, allow_ask: true, allow_inquiry: true,
            allow_booking: true, points_cap: null, calls_cap: null },
  caps: { points_cap: 5000, calls_cap: 1000 }, defaults: { points_cap: 5000, calls_cap: 1000 },
  limits: { anon_rpm: 6, key_rpm: 30 }, usage: { calls: 12, asks: 3, points: 40, rejected: 1 },
  keys: [{ id: 1, name: "合作方采购助手", prefix: "sfk_Ab12Cd", rpm: 30, status: "active", created_at: "", last_used: "2026-11-16 10:20" }],
  recent: [{ at: "2026-11-16 10:20:31", op: "catalog", who: "合作方采购助手", key: "sfk_Ab12Cd", ip: "45.33.x.x", status: 200, ms: 85, note: "" }],
  recent_ok: true, fields: Object.keys(SF_FIELDS), booking_ready: true,
  endpoints: { base: "https://kefu.example.com/agent/v1", mcp: "https://kefu.example.com/agent/mcp", path_base: "/agent/v1", path_mcp: "/agent/mcp" },
};
const DEMO_PRODUCTS = [{ id: "P00001", name: "维生素C片", category: "保健品", status: "on_sale", regulated: false },
  { id: "P00002", name: "某受管制品", category: "受管制品类", status: "on_sale", regulated: true }];

// 开 / 关前的确认（两张开关页上的同名开关也用这两句）
export const STOREFRONT_ON_CONFIRM = "打开后，别人的 AI 助手可以查你勾选公开的商品、留询盘、预约和问一般问题（受管制品永远不报价、不能改价也不能免审批）。确定打开？";
export const STOREFRONT_OFF_CONFIRM = "关闭后所有外部 AI 助手都访问不到前台（已发的钥匙保留，再打开即可继续用）。确定关闭？";
const errText = (e: any, dflt: string) => (e?.detail ? td(String(e.detail)) : t(dflt));

export default function AgentStorefrontSection({ ui, demo, ping }: { ui: Ui; demo: boolean; ping: (m: string) => void }) {
  const { Section, Row2, Btn2, Badge, GToggle, T, dark } = ui;
  const [data, setData] = useState<any>(demo ? tDemo(DEMO) : null);   // E5-3：演示数据跟界面语言（只查词典·真实数据不经过）
  const [state, setState] = useState<"" | "old" | "err">("");
  const [errMsg, setErrMsg] = useState("");
  const [form, setForm] = useState<any>(null);          // 正在改的设置（读到后初始化）
  const [picker, setPicker] = useState(false);          // 选商品展开
  const [prods, setProds] = useState<any[] | null>(null);
  const [prodErr, setProdErr] = useState("");
  const [q, setQ] = useState("");
  const [keyName, setKeyName] = useState("");
  const [keyRpm, setKeyRpm] = useState("");
  const [secret, setSecret] = useState("");             // 刚发的钥匙明文（只显示这一次）
  const [busy, setBusy] = useState(false);

  const load = async () => {
    if (demo) { setData(tDemo(DEMO)); setForm({ ...tDemo(DEMO.config) }); return; }
    try {
      const r: any = await api.agentStorefront();
      setData(r); setState(""); setErrMsg("");
      if (r?.config) setForm({ ...r.config });
    } catch (e: any) {
      if (e?.status === 404) setState((await api.backendAtLeast("1.3.75")) ? "err" : "old");
      else setState("err");
      setErrMsg(loadErrMsg(e));
    }
  };
  useEffect(() => { void load(); /* eslint-disable-next-line react-hooks/exhaustive-deps */ }, [demo]);

  const loadProducts = async (query: string) => {
    if (demo) { setProds(DEMO_PRODUCTS); return; }
    try { const r: any = await api.agentStorefrontProducts(query); setProds(r?.items || []); setProdErr(""); }
    catch (e: any) { setProds(null); setProdErr(loadErrMsg(e) || "暂时读不到，请稍后再试"); }
  };
  const run = async (fn: () => Promise<any>, ok: string) => {
    if (busy) return;
    if (demo) { ping(t("演示模式 · 登录后可用")); return; }
    setBusy(true);
    try { await fn(); ping(t(ok)); await load(); }
    catch (e: any) { if (!e?.cancelled) ping(errText(e, "操作失败，请重试")); }
    finally { setBusy(false); }
  };
  const flip = async () => {
    if (!data) return;
    const on = !data.enabled;
    if (on && !(await uiConfirm(t(STOREFRONT_ON_CONFIRM)))) return;
    if (!on && !(await uiConfirm(t(STOREFRONT_OFF_CONFIRM)))) return;
    void run(() => api.setFlag(FLAG, on), on ? "已打开" : "已关闭");
  };
  const save = () => {
    if (!form) return;
    const num = (v: any) => (v === "" || v == null ? null : Math.max(0, Math.floor(Number(v)) || 0));
    void run(() => api.agentStorefrontSave({ ...form, points_cap: num(form.points_cap), calls_cap: num(form.calls_cap) }), "已保存");
  };
  const newKey = () => {
    const nm = keyName.trim();
    if (!nm) { ping(t("请给钥匙起个名字（比如对方是哪家的 AI 助手）")); return; }
    if (demo) { ping(t("演示模式 · 登录后可用")); return; }
    void run(async () => {
      const r: any = await api.agentStorefrontKey(nm, keyRpm.trim() ? Math.max(1, Math.floor(Number(keyRpm)) || 1) : null);
      setSecret(String(r?.secret || "")); setKeyName(""); setKeyRpm("");
    }, "已发一把新钥匙");
  };
  const revoke = async (k: any) => {
    if (!(await uiConfirm(tf("停用「{x}」？对方的 AI 助手会马上用不了（最多 15 秒内生效）。", { x: k.name })))) return;
    void run(() => api.agentStorefrontRevoke(k.id), "已停用");
  };

  const inp = { minWidth: 0, padding: dark ? "8px 14px" : "7px 11px", borderRadius: dark ? 999 : 8, boxSizing: "border-box" as const,
    background: T.chipBg, border: T.chipBd, color: T.ink, fontSize: 13.5, outline: "none" };
  const hint = { fontSize: 12.5, color: T.ink3 } as const;
  const sel: Set<string> = new Set((form?.products || []) as string[]);
  const toggleProd = (id: string) => {
    const next = new Set(sel);
    if (next.has(id)) next.delete(id); else next.add(id);
    setForm({ ...form, products: Array.from(next) });
  };
  const toggleField = (f: string) => {
    const cur: string[] = form?.fields || [];
    setForm({ ...form, fields: cur.includes(f) ? cur.filter((x) => x !== f) : [...cur, f] });
  };
  const sw = (key: string, label: string, note?: string) => (
    <label style={{ display: "flex", alignItems: "center", gap: 10, fontSize: 13.5, padding: "4px 0" }}>
      <GToggle on={!!form?.[key]} onClick={() => setForm({ ...form, [key]: !form?.[key] })} />
      <span>{t(label)}</span>
      {note && <span style={hint}>{t(note)}</span>}
    </label>
  );
  const u = data?.usage;

  return (
    <Section title={t("AI 买家前台")} extra={data && !data.managed ? (
      <span title={t(data.enabled ? "已打开 · 点一下关闭" : "已关闭 · 点一下打开")} style={{ display: "inline-flex" }}>
        <GToggle on={!!data.enabled} onClick={flip} />
      </span>) : null}>
      <div style={{ ...hint, padding: "0 0 8px", lineHeight: 1.6 }}>
        {t("给别人的 AI 助手开一个前台：查你勾选公开的商品、留询盘、预约、问一般问题、凭回执号查进度。受管制品永远不报价；不能改价、不能免审批、拿不到内部数据；大单询盘自动标「需人工报价」交给销售。")}
      </div>
      {state === "old" && <div style={{ fontSize: 13.5, color: T.ink3, padding: "8px 0" }}>{t("当前服务器版本暂不支持此功能，升级后即可使用")}</div>}
      {state === "err" && <LoadFail msg={errMsg} color={T.ink3} style={{ padding: "8px 0" }} onRetry={() => { setState(""); setErrMsg(""); void load(); }} />}
      {!data && !state && <div style={{ fontSize: 13.5, color: T.ink3, padding: "8px 0" }}>{t("正在读取…")}</div>}
      {data?.managed && <div style={{ fontSize: 13.5, color: T.ink3, padding: "8px 0" }}>{td(String(data.note || ""))}</div>}
      {data && !data.managed && form && (<>
        {/* 对外地址 */}
        <div style={{ borderTop: T.rowLine, padding: "10px 0 6px" }}>
          <div style={{ fontSize: 14, fontWeight: 600, marginBottom: 4 }}>{t("对外地址")}</div>
          {data.endpoints?.base ? (<>
            {[["接口", data.endpoints.base], ["MCP", data.endpoints.mcp]].map(([k, v]) => (
              <div key={k} style={{ display: "flex", alignItems: "center", gap: 10, fontSize: 13, padding: "2px 0", flexWrap: "wrap" }}>
                <span style={{ width: 60, color: T.ink2 }}>{k === "MCP" ? "MCP" : t(k)}</span>
                <span style={{ fontFamily: "ui-monospace, SFMono-Regular, Menlo, monospace", color: T.body, wordBreak: "break-all", flex: "1 1 200px" }}>{v}</span>
                <Btn2 onClick={async () => ping((await copyText(String(v))) ? t("已复制") : t("复制失败，请手动选中复制"))}>{t("复制")}</Btn2>
              </div>
            ))}
          </>) : (
            <div style={hint}>{tf("对外客服域名还没配置，地址是对外客服域名加 {a}（MCP：{b}），请联系服务台确认域名。", { a: data.endpoints?.path_base || "/agent/v1", b: data.endpoints?.path_mcp || "/agent/mcp" })}</div>
          )}
          <div style={{ ...hint, marginTop: 4 }}>{t("给对方开发者的接入说明（中英对照·含 MCP 用法与边界）请向服务方索取。")}</div>
        </div>
        {/* 能力 */}
        <div style={{ borderTop: T.rowLine, padding: "10px 0 6px" }}>
          <div style={{ fontSize: 14, fontWeight: 600, marginBottom: 4 }}>{t("开放哪些能力")}</div>
          {sw("allow_ask", "问一般问题", "只用对客资料库回答")}
          {sw("allow_inquiry", "提交询盘", "进「询盘」交给销售跟进")}
          {sw("allow_booking", "预约", data.booking_ready ? "" : "先在「助手与自动化 › 预约」设好并打开才生效")}
          {sw("anonymous", "允许匿名访问", tf("不带钥匙也能用，但每个来源每分钟最多 {n} 次", { n: data.limits?.anon_rpm ?? 6 }))}
        </div>
        {/* 公开字段 */}
        <div style={{ borderTop: T.rowLine, padding: "10px 0 6px" }}>
          <div style={{ fontSize: 14, fontWeight: 600, marginBottom: 4 }}>{t("商品对外公开哪些字段")}</div>
          <div style={{ display: "flex", flexWrap: "wrap", gap: "6px 16px" }}>
            {(data.fields || Object.keys(SF_FIELDS)).map((f: string) => (
              <label key={f} style={{ display: "inline-flex", alignItems: "center", gap: 6, fontSize: 13.5, cursor: "pointer" }}>
                <input type="checkbox" checked={(form.fields || []).includes(f)} onChange={() => toggleField(f)} />
                {t(SF_FIELDS[f] || f)}
              </label>
            ))}
          </div>
          <div style={{ ...hint, marginTop: 4 }}>{t("商品名和编号总会给出；价格只有零售参考价一格，受管制品勾了也不带价格。")}</div>
        </div>
        {/* 公开商品 */}
        <div style={{ borderTop: T.rowLine, padding: "10px 0 6px" }}>
          <div style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
            <div style={{ fontSize: 14, fontWeight: 600, flex: 1 }}>{t("对外公开的商品")} <span style={{ fontWeight: 400, color: T.ink3, fontSize: 13 }}>{tf("已选 {n} 个", { n: sel.size })}</span></div>
            <Btn2 onClick={() => { const o = !picker; setPicker(o); if (o && prods === null) void loadProducts(""); }}>{t(picker ? "收起" : "选择商品")}</Btn2>
          </div>
          {!sel.size && <div style={hint}>{t("还没选任何商品——外部 AI 助手查到的目录是空的。")}</div>}
          {picker && (
            <div style={{ padding: "8px 0 0" }}>
              <div style={{ display: "flex", gap: 8, marginBottom: 6 }}>
                <input value={q} onChange={(e) => setQ(e.target.value)} placeholder={t("按名称或编号搜")} aria-label={t("按名称或编号搜")}
                  onKeyDown={(e) => { if (e.key === "Enter" && !(e.nativeEvent as any).isComposing) void loadProducts(q.trim()); }} style={{ ...inp, flex: "1 1 200px" }} />
                <Btn2 onClick={() => void loadProducts(q.trim())}>{t("搜索")}</Btn2>
              </div>
              {prodErr && <LoadFail msg={prodErr} color={T.ink3} onRetry={() => void loadProducts(q.trim())} />}
              {prods === null && !prodErr && <div style={hint}>{t("正在读取…")}</div>}
              {prods && !prods.length && <div style={hint}>{t("没有找到商品")}</div>}
              <div style={{ maxHeight: 280, overflowY: "auto" }}>
                {(prods || []).map((p: any, i: number) => (
                  <Row2 key={p.id} i={i}>
                    <input type="checkbox" checked={sel.has(p.id)} onChange={() => toggleProd(p.id)} aria-label={p.name} />
                    <span style={{ flex: 1, minWidth: 0, fontSize: 13.5, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{p.name} <span style={{ color: T.ink3 }}>{p.id}</span></span>
                    {p.regulated && <Badge c="w">{t("受管制 · 永不报价")}</Badge>}
                    {p.status && p.status !== "on_sale" && <Badge c="n">{t("暂不供应")}</Badge>}
                  </Row2>
                ))}
              </div>
            </div>
          )}
        </div>
        {/* 预算 */}
        <div style={{ borderTop: T.rowLine, padding: "10px 0 6px" }}>
          <div style={{ fontSize: 14, fontWeight: 600, marginBottom: 4 }}>{t("每日预算")}</div>
          <div style={{ display: "flex", gap: 16, flexWrap: "wrap" }}>
            {[["points_cap", "每天最多花多少积分"], ["calls_cap", "每天最多接待多少次"]].map(([k, label]) => (
              <label key={k} style={{ display: "flex", alignItems: "center", gap: 8, fontSize: 13.5 }}>
                <span style={{ color: T.ink2 }}>{t(label)}</span>
                <input type="number" min={0} value={form[k] ?? ""} placeholder={String(data.defaults?.[k] ?? "")}
                  onChange={(e) => setForm({ ...form, [k]: e.target.value })} style={{ ...inp, width: 120 }} aria-label={t(label)} />
              </label>
            ))}
          </div>
          <div style={{ ...hint, marginTop: 4 }}>
            {t("留空＝用默认值，0＝不限；到顶后外部 AI 助手只会收到「今天名额已用完」，并告诉你一次。和网页客服的名额分开算。")}
          </div>
          <div style={{ fontSize: 13, color: T.body, marginTop: 6 }}>
            {u ? <>{tf("今天：接待 {n} 次 · 问答 {a} 次 · 拦下 {r} 次", { n: u.calls ?? 0, a: u.asks ?? 0, r: u.rejected ?? 0 })}
              {" · "}{u.points == null ? t("积分暂时统计不到") : tf("约 {p} 积分", { p: u.points })}</> : t("今天的用量暂时读不到")}
          </div>
        </div>
        <div style={{ display: "flex", justifyContent: "flex-end", padding: "6px 0 10px" }}>
          <Btn2 primary onClick={save}>{t("保存设置")}</Btn2>
        </div>
        {/* 钥匙 */}
        <div style={{ borderTop: T.rowLine, padding: "10px 0 6px" }}>
          <div style={{ fontSize: 14, fontWeight: 600, marginBottom: 4 }}>{t("访问钥匙")}</div>
          <div style={hint}>{tf("发给认识的合作方 AI 助手：带钥匙的按钥匙限速（默认每分钟 {n} 次），能在下面的记录里认出是谁。", { n: data.limits?.key_rpm ?? 30 })}</div>
          {secret && (
            <div role="status" style={{ margin: "8px 0", padding: "10px 12px", borderRadius: 10, border: T.chipBd, background: T.chipBg }}>
              <div style={{ fontSize: 13, fontWeight: 600 }}>{t("钥匙只显示这一次，请复制后交给对方；丢了就停用再发一把新的。")}</div>
              <div style={{ display: "flex", alignItems: "center", gap: 8, marginTop: 6, flexWrap: "wrap" }}>
                <span style={{ fontFamily: "ui-monospace, SFMono-Regular, Menlo, monospace", wordBreak: "break-all", flex: "1 1 220px" }}>{secret}</span>
                <Btn2 onClick={async () => ping((await copyText(secret)) ? t("已复制") : t("复制失败，请手动选中复制"))}>{t("复制")}</Btn2>
                <Btn2 onClick={() => setSecret("")}>{t("我已保存")}</Btn2>
              </div>
            </div>
          )}
          {(data.keys || []).map((k: any, i: number) => (
            <Row2 key={k.id} i={i}>
              <div style={{ flex: 1, minWidth: 0 }}>
                <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap" }}>
                  <span style={{ fontWeight: 600 }}>{k.name}</span>
                  <span style={{ fontFamily: "ui-monospace, SFMono-Regular, Menlo, monospace", color: T.ink3, fontSize: 12 }}>{k.prefix}…</span>
                  <Badge c={k.status === "active" ? "g" : "n"}>{t(k.status === "active" ? "有效" : "已停用")}</Badge>
                </div>
                <div style={{ fontSize: 12, color: T.ink3, marginTop: 2 }}>
                  {tf("每分钟 {n} 次", { n: k.rpm ?? data.limits?.key_rpm ?? 30 })}{" · "}{k.last_used ? tf("最近使用 {x}", { x: k.last_used }) : t("还没用过")}
                </div>
              </div>
              {k.status === "active" && <Btn2 onClick={() => revoke(k)}>{t("停用")}</Btn2>}
            </Row2>
          ))}
          <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap", paddingTop: 8 }}>
            <input value={keyName} maxLength={40} onChange={(e) => setKeyName(e.target.value)} placeholder={t("钥匙名字（对方是谁）")} aria-label={t("钥匙名字（对方是谁）")} style={{ ...inp, flex: "1 1 200px" }} />
            <input type="number" min={1} max={600} value={keyRpm} onChange={(e) => setKeyRpm(e.target.value)} placeholder={t("每分钟次数")} aria-label={t("每分钟次数")} style={{ ...inp, width: 110 }} />
            <Btn2 onClick={newKey}>{t("发一把钥匙")}</Btn2>
          </div>
        </div>
        {/* 最近调用 */}
        <div style={{ borderTop: T.rowLine, padding: "10px 0 2px" }}>
          <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
            <div style={{ fontSize: 14, fontWeight: 600, flex: 1 }}>{t("最近调用")}</div>
            <Btn2 onClick={() => void load()}>{t("刷新")}</Btn2>
          </div>
          <div style={hint}>{t("只记时间、做了什么、谁（钥匙名或「匿名」+ 打码的来源）、结果和耗时，不存对方发来的内容。")}</div>
          {!data.recent_ok && <LoadFail msg="" color={T.ink3} onRetry={() => void load()} />}
          {data.recent_ok && !(data.recent || []).length && <div style={{ ...hint, padding: "6px 0" }}>{t("还没有外部 AI 助手来过")}</div>}
          {data.recent_ok && (data.recent || []).slice(0, 50).map((c: any, i: number) => (
            <Row2 key={`${c.at}-${i}`} i={i}>
              <span style={{ color: T.ink3, fontSize: 12, flex: "0 0 auto", fontVariantNumeric: "tabular-nums" }}>{String(c.at || "").slice(5)}</span>
              <span style={{ fontSize: 13.5, flex: "0 0 auto" }}>{t(SF_OPS[c.op] || SF_OPS.other)}</span>
              <span style={{ flex: 1, minWidth: 0, fontSize: 13, color: T.body, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                {c.who === "匿名" ? t("匿名") : c.who}{c.key ? ` · ${c.key}…` : ""}{c.ip ? ` · ${c.ip}` : ""}
              </span>
              <Badge c={c.status < 300 ? "g" : c.status >= 500 ? "w" : "n"}>{t(statusText(Number(c.status) || 0))}</Badge>
            </Row2>
          ))}
        </div>
      </>)}
    </Section>
  );
}
