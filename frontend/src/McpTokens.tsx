// 个人资料 → 设备与会话 →「接入我的 AI 工具」：员工在自己常用的、支持 MCP 的 AI 工具里接入 Lucia 用的个人令牌。本人建（
// 要再验身·明文只显示这一次）/ 作废 / 看服务器地址。权限 = 本人自己的权限。后端 poc_pharma/mcp_server.py。读接口失败三
// 态：404 = 需要升级服务端 / 其它 = LoadFail + 重试 / 读到才显示。不用原生弹窗（确认走 uiConfirm）。文案只写「支持 MCP
// 的 AI 工具」，不写任何具体产品名或厂商名。
import { useEffect, useState } from "react";
import { apiReq, withReauth } from "./api";
import { t, td, tf } from "./i18n";
import { uiConfirm } from "./confirm";
import { copyText } from "./copyText";
import { LoadFail, loadErrMsg } from "./panelState";

const C = { ink: "#18171d", ink2: "#55535f", ink3: "#8d8a99", bd: "#ebe9f1", acc: "#6d28d9", red: "#d93f3f", bg: "#f6f5f9" };
const MONO = 'ui-monospace, "SF Mono", Menlo, Consolas, monospace';

const mcpApi = {
  list: () => apiReq("/api/dashboard/me/mcp-tokens", { retries: 0 }),
  create: (name: string, expires_days: number | null) =>
    withReauth(() => apiReq("/api/dashboard/me/mcp-tokens", { method: "POST", body: { name, expires_days } })),
  revoke: (id: string) => apiReq(`/api/dashboard/me/mcp-tokens/${encodeURIComponent(id)}/revoke`, { method: "POST", body: {} }),
};

const STATE: Record<string, string> = { active: "有效", revoked: "已作废", expired: "已过期" };
const btn = (primary?: boolean) => ({ height: 30, padding: "0 12px", borderRadius: 8, fontSize: 13, cursor: "pointer", fontWeight: 500,
  background: primary ? C.acc : "#fff", border: `1px solid ${primary ? C.acc : "#d9d5e3"}`, color: primary ? "#fff" : "#2a2733" } as const);

export default function McpTokens({ demo }: { demo: boolean }) {
  const [data, setData] = useState<any>(demo ? { enabled: true, server_url: "https://lucia.example.com/mcp", tokens: [] } : null);
  const [state, setState] = useState<"" | "old" | "err">("");
  const [errMsg, setErrMsg] = useState("");
  const [name, setName] = useState("");
  const [fresh, setFresh] = useState<string>("");
  const [msg, setMsg] = useState("");
  const [busy, setBusy] = useState(false);

  const load = async () => {
    if (demo) return;
    try { setData(await mcpApi.list()); setState(""); setErrMsg(""); }
    catch (e: any) { setState(e?.status === 404 ? "old" : "err"); setErrMsg(loadErrMsg(e)); }
  };
  useEffect(() => { void load(); }, [demo]);   // load 只依赖 demo

  const run = async (fn: () => Promise<any>) => {
    if (busy) return;
    if (demo) { setMsg(t("演示模式 · 登录后可用")); return; }
    setBusy(true); setMsg("");
    try { await fn(); await load(); }
    catch (e: any) { setMsg(e?.detail ? td(String(e.detail)) : t("操作失败，请稍后重试")); }
    finally { setBusy(false); }
  };

  return (
    <div data-qk-mcp-tokens style={{ marginTop: 18 }}>
      <div style={{ fontSize: 14, fontWeight: 600, color: C.ink, padding: "8px 0 4px" }}>{t("接入我的 AI 工具")}</div>
      <div style={{ fontSize: 12.5, color: C.ink3, lineHeight: 1.6, paddingBottom: 8 }}>
        {t("在你常用的、支持 MCP 的 AI 工具里添加一个远程 MCP 服务器，就能在那里问 AI 同事、查知识库、看待办、起草。权限和你本人在 Lucia 里一样；要动数据的操作只会给草稿，审批要回到 Lucia 里批。")}
      </div>
      {state === "old" && <div style={{ fontSize: 13, color: C.ink3, padding: "6px 0" }}>{t("当前服务器版本暂不支持此功能，升级后即可使用")}</div>}
      {state === "err" && <LoadFail msg={errMsg} onRetry={() => { setState(""); void load(); }} />}
      {!data && !state && <div style={{ fontSize: 13, color: C.ink3, padding: "6px 0" }}>{t("正在读取…")}</div>}
      {data && !data.enabled && <div style={{ fontSize: 13, color: C.ink3, padding: "6px 0" }}>{td(data.reason || "AI 工具接入没有打开（老板可在「员工与权限 → 权限开关」里打开）")}</div>}
      {data && data.enabled && <>
        <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap", fontSize: 13, padding: "4px 0" }}>
          <span style={{ color: C.ink2 }}>{t("服务器地址")}</span>
          <code style={{ fontFamily: MONO, fontSize: 12.5, wordBreak: "break-all" }}>{data.server_url}</code>
          <button type="button" style={btn()} onClick={async () => setMsg((await copyText(String(data.server_url))) ? t("已复制") : t("复制失败，请手动选中复制"))}>{t("复制")}</button>
        </div>
        <div style={{ fontSize: 12, color: C.ink3, paddingBottom: 6 }}>{t("认证方式：Bearer 令牌（把下面建的令牌填进 AI 工具的认证设置里）")}</div>
        {fresh && (
          <div role="alert" style={{ border: `1px solid #e4dcf7`, background: "#faf8ff", borderRadius: 12, padding: "10px 12px", margin: "6px 0" }}>
            <div style={{ fontSize: 13, fontWeight: 600 }}>{t("新令牌只显示这一次，请马上复制保存")}</div>
            <div style={{ display: "flex", gap: 8, alignItems: "center", marginTop: 6, flexWrap: "wrap" }}>
              <code style={{ fontFamily: MONO, fontSize: 12.5, wordBreak: "break-all", flex: "1 1 240px" }}>{fresh}</code>
              <button type="button" style={btn()} onClick={async () => setMsg((await copyText(fresh)) ? t("已复制") : t("复制失败，请手动选中复制"))}>{t("复制")}</button>
              <button type="button" style={btn()} onClick={() => setFresh("")}>{t("我已保存")}</button>
            </div>
          </div>
        )}
        <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap", padding: "6px 0" }}>
          <input value={name} maxLength={30} onChange={(e) => setName(e.target.value)} placeholder={t("令牌名字，例如：我的笔记本")} aria-label={t("令牌名字")}
            style={{ height: 30, borderRadius: 8, border: `1px solid #e3e0ea`, padding: "0 10px", fontSize: 13, flex: "1 1 200px", minWidth: 0 }} />
          <button type="button" style={btn(true)} disabled={busy} onClick={() => {
            if (!name.trim()) { setMsg(t("请给令牌起个名字")); return; }
            void run(async () => { const r: any = await mcpApi.create(name.trim(), 90); setFresh(String(r.token || "")); setName(""); });
          }}>{t("新建令牌")}</button>
        </div>
        <div style={{ fontSize: 12, color: C.ink3 }}>{t("令牌 90 天后自动过期；换电脑或不用了就作废它。")}</div>
        {(data.tokens || []).length === 0 && <div style={{ fontSize: 13, color: C.ink3, padding: "6px 0" }}>{t("还没有接入令牌")}</div>}
        {(data.tokens || []).map((k: any) => (
          <div key={k.token_id} style={{ display: "flex", alignItems: "center", gap: 10, padding: "8px 0", borderTop: `1px solid ${C.bd}`, flexWrap: "wrap" }}>
            <div style={{ flex: 1, minWidth: 0 }}>
              <div style={{ fontSize: 13.5, fontWeight: 500 }}>{k.name} <span style={{ fontSize: 12, color: k.state === "active" ? "#15803d" : C.ink3 }}>{t(STATE[k.state] || "有效")}</span></div>
              <div style={{ fontSize: 12, color: C.ink3 }}>
                <code style={{ fontFamily: MONO }}>{k.masked}</code>
                {k.expires_at ? ` · ${tf("到期 {x}", { x: String(k.expires_at).slice(0, 10) })}` : ""}
                {k.last_used_at ? ` · ${tf("最近使用 {x}", { x: String(k.last_used_at).slice(0, 10) })}` : ""}
              </div>
            </div>
            {k.state === "active" && <button type="button" style={{ ...btn(), color: C.red }} disabled={busy} onClick={async () => {
              if (await uiConfirm(tf("作废令牌「{x}」？用它接入的 AI 工具会立刻断开。", { x: k.name }))) void run(() => mcpApi.revoke(k.token_id));
            }}>{t("作废")}</button>}
          </div>
        ))}
      </>}
      {msg && <div role="status" style={{ fontSize: 12.5, color: C.ink2, paddingTop: 6 }}>{msg}</div>}
    </div>
  );
}
