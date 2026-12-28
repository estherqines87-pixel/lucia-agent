// 设置页「已接入的 MCP」（MCP 接入首批）——老板专属。老板在这里能：看（名称 / 只读 / 状态 / 钉死的指纹 / 最近调用）、停
// 用或启用、填或清云存储连接信息。**没有「添加服务器」**：新增 MCP 只能由服务方随版本登记并钉指纹（后端
// shared/mcp_registry），客户不能自己接任意 MCP。冻结（指纹对不上）也不能在这里解——要服务方核查后随新版本恢复。外观照设
// 置页同一套卡片 / 行 / 按钮（由 LiquidApp 传进来）：一区一个主按钮、紫色只给主按钮、不加发光。
import { useEffect, useState } from "react";
import { api } from "./api";
import { t, tDemo, tf } from "./i18n";
import { uiConfirm } from "./confirm";

type Ui = { Section: any; Row2: any; Btn2: any; Badge: any; GToggle: any; T: any; dark: boolean };

// 状态 → [文案, 徽标色]
export const MCP_STATE: Record<string, [string, string]> = {
  ok: ["正常", "g"],
  off: ["已停用", "n"],
  not_configured: ["未开通", "n"],
  unavailable: ["连接不上", "w"],
  frozen: ["已冻结 · 安全校验没通过", "w"],
};
export const MCP_LABEL: Record<string, string> = { company_files: "公司文件服务器", cloud_storage: "云存储" };
export const MCP_HINT: Record<string, string> = {
  company_files: "装机时指定的公司共享文件夹（与内容中心「服务器文件夹导入」同一个目录）",
  cloud_storage: "S3 兼容对象存储（AWS S3、阿里云 OSS、腾讯云 COS、MinIO 等）",
};
// 没开通时怎么开（公司文件服务器要服务台在装机配置里指定目录；云存储老板自己填）
export const MCP_HOWTO: Record<string, string> = {
  company_files: "需要服务台在装机配置里指定公司共享文件夹后才能开通",
  cloud_storage: "填好连接信息即可开通",
};
// 保存云存储后的自检结果（后端 code → 人话）
export const MCP_CHECK: Record<string, string> = {
  ok: "连接成功",
  not_configured: "连接信息没保存上，请重新填写",
  access_denied: "云存储拒绝了访问，请检查 Access Key 的权限",
  unreachable: "连不上这个地址，请检查网络和地址",
  blocked_host: "这个地址不允许使用（本机地址、云服务器元数据地址等）",
  https_required: "公网的云存储必须用 https 地址",
  unresolvable: "这个地址解析不了，请检查拼写",
  upstream_error: "云存储返回了错误，请检查地址和区域",
  bad_response: "云存储返回的内容无法识别，请检查地址",
  redirect_refused: "云存储要求跳转到别的地址，请改填它跳转后的地址",
  frozen: "安全校验没通过，已自动冻结，请联系服务台",
  timeout: "连接超时，请稍后再试",
  host_unreachable: "安全隔离服务没在运行，请联系服务台",
};
export const MCP_TOOL: Record<string, string> = {
  browse_company_files: "浏览", search_company_files: "搜索", view_company_file: "查看",
};

const DEMO = {
  enabled: true, encryption_ready: true,
  servers: [
    { id: "company_files", label: "公司文件服务器", read_only: true, state: "ok", configurable: false, config: null,
      code_pin: "d5eec954883e9bc37a55d401c8ec3778378b175a8386b819eeb29e062d1463dd",
      tools: [{ name: "list_directory" }, { name: "search_files" }, { name: "get_file_info" }, { name: "read_text_file" }],
      recent: [{ at: Math.floor(Date.now() / 1000) - 3600, who: "Lucas Grant", ai_tool: "search_company_files", ok: true, code: "ok" }] },
    { id: "cloud_storage", label: "云存储", read_only: true, state: "not_configured", configurable: true, config: null,
      code_pin: "2152e30efa34664856d8a6c08bda0037836b273133030b0ecc32344369f7aca4",
      tools: [{ name: "list_buckets" }, { name: "list_objects" }, { name: "search_objects" }, { name: "head_object" }, { name: "read_text_object" }],
      recent: [] },
  ],
};

const MONO = "ui-monospace, SFMono-Regular, Menlo, Consolas, monospace";
const short = (h: string) => (h && h.length > 16 ? `${h.slice(0, 8)}…${h.slice(-4)}` : h || "");
const when = (at: number) => {
  const d = new Date((at || 0) * 1000);
  const p = (n: number) => String(n).padStart(2, "0");
  return `${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
};

export default function McpSection({ ui, demo, ping }: { ui: Ui; demo: boolean; ping: (m: string) => void }) {
  const { Section, Row2, Btn2, Badge, GToggle, T, dark } = ui;
  const [data, setData] = useState<any>(demo ? tDemo(DEMO) : null);   // E5-3：演示数据跟界面语言（只查词典·真实数据不经过）
  const [err, setErr] = useState("");
  const [form, setForm] = useState<any>(null);   // 云存储连接表单（null=收起）
  const load = async (refresh = false) => {
    if (demo) { setData(tDemo(DEMO)); return; }
    try { setData(await api.mcpServers(refresh)); setErr(""); }
    catch (e: any) { setErr(e?.detail || "暂时连接不上，请稍后再试"); }
  };
  useEffect(() => { load(); /* eslint-disable-next-line react-hooks/exhaustive-deps */ }, [demo]);

  const toggle = async (s: any) => {
    const on = s.state === "off";
    if (!on && !(await uiConfirm(t("停用后 AI 同事就不能再读这个数据源，随时可以重新启用。继续？")))) return;
    if (demo) { ping(on ? "已启用（演示）" : "已停用（演示）"); return; }
    try { await api.mcpSetEnabled(s.id, on); ping(on ? "已启用" : "已停用"); await load(); }
    catch (e: any) { ping(e?.detail || "操作没成功，请重试"); }
  };
  const openForm = (s: any) => {
    const c = s.config || {};
    setForm({ endpoint: c.endpoint || "", region: c.region || "", access_key_id: "", secret_access_key: "",
              path_style: c.path_style !== false, buckets: (c.buckets || []).join(", ") });
  };
  const saveCloud = async () => {
    const f = form || {};
    if (!f.endpoint.trim() || !f.access_key_id.trim() || !f.secret_access_key.trim()) { ping("请把地址、Access Key、Secret Key 填完整"); return; }
    if (demo) { ping("连接成功（演示）"); setForm(null); return; }
    try {
      const r = await api.mcpSaveCloud({ endpoint: f.endpoint.trim(), region: f.region.trim(), access_key_id: f.access_key_id.trim(),
        secret_access_key: f.secret_access_key.trim(), path_style: !!f.path_style,
        buckets: String(f.buckets || "").split(/[,，\s]+/).map((x: string) => x.trim()).filter(Boolean) });
      ping(r?.ok ? tf("连接成功 · 能看到 {n} 个桶", { n: r.buckets || 0 }) : (MCP_CHECK[r?.code] || "连接没成功，请检查填写的信息"));
      if (r?.ok) setForm(null);
      await load();
    } catch (e: any) { ping(e?.detail || "保存没成功，请重试"); }
  };
  const clearCloud = async () => {
    if (!(await uiConfirm(t("清除云存储连接信息？AI 同事将不能再读云存储。")))) return;
    if (demo) { ping("已清除（演示）"); return; }
    try { await api.mcpClearCloud(); ping("已清除"); setForm(null); await load(); }
    catch (e: any) { ping(e?.detail || "操作没成功，请重试"); }
  };

  const inp = { flex: 1, minWidth: 0, padding: dark ? "8px 14px" : "7px 11px", borderRadius: dark ? 999 : 8, boxSizing: "border-box" as const,
    background: T.chipBg, border: T.chipBd, color: T.ink, fontSize: 13.5, outline: "none" };
  const field = (label: string, key: string, ph: string, secret = false) => (
    <label style={{ display: "flex", alignItems: "center", gap: 10, fontSize: 13 }}>
      <span style={{ width: 120, flex: "0 0 auto", color: T.ink2 }}>{/[\u4e00-\u9fff]/.test(label) ? t(label) : label}</span>
      <input type={secret ? "password" : "text"} autoComplete="off" spellCheck={false} value={form?.[key] || ""} placeholder={ph}
        onChange={(e) => setForm({ ...form, [key]: e.target.value })} style={inp} />
    </label>
  );
  const servers: any[] = data?.servers || [];
  return (
    <Section title={t("已接入的 MCP")} extra={data?.enabled !== false && <Btn2 onClick={() => load(true)}>{t("重新检查")}</Btn2>}>
      {!data && !err && <div style={{ fontSize: 13.5, color: T.ink3, padding: "10px 0" }}>{t("正在读取…")}</div>}
      {err && <div style={{ fontSize: 13.5, color: T.ink3, padding: "10px 0" }}>{t(err)}</div>}
      {data?.enabled === false && !servers.length && (
        <div style={{ fontSize: 13.5, color: T.ink3, padding: "10px 0" }}>{t("MCP 接入只在企业自己的独立部署上开放")}</div>)}
      {servers.map((s: any, i: number) => {
        const st = MCP_STATE[s.state] || MCP_STATE.unavailable;
        const last = (s.recent || [])[0];
        return (
          <div key={s.id}>
            <Row2 i={i}>
              <div style={{ flex: 1, minWidth: 0 }}>
                <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap" }}>
                  <span style={{ fontWeight: 600 }}>{t(MCP_LABEL[s.id] || s.label)}</span>
                  {s.read_only && <Badge c="n">{t("只读")}</Badge>}
                  <Badge c={st[1]}>{t(st[0])}</Badge>
                </div>
                <div style={{ fontSize: 12.5, color: T.ink3, marginTop: 3 }}>
                  {t(MCP_HINT[s.id] || "")}{s.state === "not_configured" ? ` · ${t(MCP_HOWTO[s.id] || "")}` : ""}
                  {s.config?.endpoint ? ` · ${s.config.endpoint}` : ""}
                </div>
                <div style={{ fontSize: 12, color: T.ink3, marginTop: 3 }} title={s.code_pin}>
                  {t("钉死的指纹")} <span style={{ fontFamily: MONO }}>{short(s.code_pin)}</span>
                  {" · "}{tf("{n} 个只读工具", { n: (s.tools || []).length })}
                </div>
                <div style={{ fontSize: 12, color: T.ink3, marginTop: 3 }}>
                  {t("最近调用")}：{last
                    ? `${last.who || ""} · ${when(last.at)} · ${t(MCP_TOOL[last.ai_tool] || "调用")}${last.ok ? "" : ` · ${t("被拦下")}`}`
                    : t("还没有调用")}
                </div>
              </div>
              {s.configurable && <Btn2 onClick={() => (form ? setForm(null) : openForm(s))}>{t(s.config ? "修改连接" : "填写连接")}</Btn2>}
              <span title={t(s.state === "off" ? "已停用 · 点一下重新启用" : "启用中 · 点一下停用")} style={{ display: "inline-flex" }}>
                <GToggle on={s.state !== "off"} onClick={() => toggle(s)} />
              </span>
            </Row2>
            {s.configurable && form && (
              <div style={{ display: "flex", flexDirection: "column", gap: 8, padding: "6px 0 12px" }}>
                {!data?.encryption_ready && !demo && (
                  <div style={{ fontSize: 12.5, color: T.ink3 }}>{t("本机还没有配置加密密钥，为安全起见暂不保存云存储凭证，请联系服务台")}</div>)}
                {field("服务地址", "endpoint", "https://s3.ap-southeast-1.amazonaws.com")}
                {field("区域", "region", "us-east-1")}
                {field("Access Key", "access_key_id", s.config?.key_hint || "")}
                {field("Secret Key", "secret_access_key", s.config ? t("已保存 · 修改时需重新填写") : "", true)}
                {field("只许访问的桶", "buckets", t("可不填 · 多个用逗号隔开"))}
                <label style={{ display: "flex", alignItems: "center", gap: 10, fontSize: 13 }}>
                  <span style={{ width: 120, flex: "0 0 auto", color: T.ink2 }}>{t("路径式访问")}</span>
                  <GToggle on={!!form.path_style} onClick={() => setForm({ ...form, path_style: !form.path_style })} />
                  <span style={{ color: T.ink3, fontSize: 12.5 }}>{t("MinIO、Ceph 一般打开；AWS、阿里云 OSS 一般关闭")}</span>
                </label>
                <div style={{ display: "flex", gap: 10, justifyContent: "flex-end", flexWrap: "wrap" }}>
                  {s.config && <Btn2 onClick={clearCloud}>{t("清除连接信息")}</Btn2>}
                  <Btn2 onClick={() => setForm(null)}>{t("取消")}</Btn2>
                  <Btn2 primary onClick={saveCloud}>{t("保存并检查")}</Btn2>
                </div>
              </div>
            )}
          </div>
        );
      })}
      {servers.length > 0 && (
        <div style={{ fontSize: 12.5, color: T.ink3, padding: "10px 0 2px", borderTop: T.rowLine, lineHeight: 1.6 }}>
          {t("AI 同事只能读，不能修改、删除或上传文件；只有老板和经理能让 AI 访问。新增数据源只能由服务方随版本登记并校验，不能在这里自行添加。")}
        </div>)}
    </Section>
  );
}
