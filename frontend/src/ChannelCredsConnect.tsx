// 新增消息渠道的「粘贴凭证」接入：钉钉 / LINE / Zalo / Slack / Teams。
//
// 用法（系统状态 / 系统上线页的渠道卡）：
//   import { openCredsConnect } from "./ChannelCredsConnect";
//   openCredsConnect("dingtalk", { onChange: reload, onClose })
// 自己挂一个根节点、关闭即卸载。流程：怎么开通（几步）→ 粘贴平台给的几项 →「保存并检查」（后端先向平台核对一次才保存·
// 令牌加密存本机）→ 已连接 / 失败时显示固定话术的原因与下一步。断开要先确认（uiConfirm）。
// 这几家没有给服务商的一键授权代建，也不允许对它们的后台做自动点击——所以是在平台官方后台建好应用后粘贴。
// 读接口失败分三态：404＝需要升级服务端；其它＝LoadFail（后端说明 + 重试）；读到才显示。
import { useEffect, useState, type CSSProperties } from "react";
import { createRoot } from "react-dom/client";
import { b6Api } from "./api";
import { copyText } from "./copyText";
import { uiConfirm } from "./confirm";
import { t, td, useLang } from "./i18n";
import { LoadFail, loadErrMsg } from "./panelState";

export type CredsKey = "dingtalk" | "line" | "zalo" | "slack" | "teams";

const FONT = '"Inter", -apple-system, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif';
const C = { ink: "#18171d", ink2: "#55535f", ink3: "#8d8a99", bd: "#ebe9f1", acc: "#6d28d9", ok: "#15803d", warn: "#c2410c" };

const NAMES: Record<CredsKey, string> = { dingtalk: "钉钉", line: "LINE", zalo: "Zalo", slack: "Slack", teams: "Microsoft Teams" };
const STEPS: Record<CredsKey, string[]> = {
  dingtalk: ["在钉钉开发者后台创建「企业内部应用」，添加「机器人」能力", "消息接收模式选「Stream 模式」（不需要公网地址）",
    "在「凭证与基础信息」里复制 Client ID 和 Client Secret 粘贴到下面", "发布应用后，员工在钉钉里单聊机器人或在群里 @ 它，发送「绑定 认领码」即可用自己的身份派活"],
  line: ["在 LINE Developers 创建 Messaging API 频道", "复制长期 Channel access token 和 Channel secret 粘贴到下面",
    "把下面的回调地址填到频道的 Webhook URL，并打开「Use webhook」", "客户发来的消息由 AI 客服回复，首次对话会先说明自己是 AI 助手"],
  zalo: ["在 Zalo for Developers 创建应用并关联你的 Official Account", "复制 App ID、App secret、OA secret key，授权后拿到 Refresh token",
    "把下面的回调地址填到应用的 Webhook，勾选「用户发送消息」事件", "客户发来的消息由 AI 客服回复，首次对话会先说明自己是 AI 助手"],
  slack: ["在 api.slack.com/apps 创建应用，加上 chat:write、im:history、app_mentions:read 等权限并安装到工作区",
    "复制 Bot User OAuth Token（xoxb- 开头）和 Signing Secret 粘贴到下面",
    "在 Event Subscriptions 里填下面的回调地址，订阅 message.im 和 app_mention", "团队成员私聊机器人或在频道里 @ 它，发送「绑定 认领码」即可用自己的身份派活"],
  teams: ["在 Azure 门户创建 Azure Bot，记下 Microsoft App ID 并生成客户端密码", "把下面的回调地址填到「消息传送终结点」，并打开 Microsoft Teams 频道",
    "把 App ID、客户端密码和租户 ID 粘贴到下面（三项都要填·租户 ID 在 Azure 门户里这个应用的「概览」页）", "团队成员在 Teams 里私聊机器人，发送「绑定 认领码」即可用自己的身份派活"],
};
const FIELD_LABEL: Record<string, string> = {
  DINGTALK_CLIENT_ID: "Client ID（原 AppKey）", DINGTALK_CLIENT_SECRET: "Client Secret（原 AppSecret）",
  DINGTALK_ROBOT_CODE: "机器人编码 RobotCode（与 Client ID 相同可不填）",
  LINE_CHANNEL_ACCESS_TOKEN: "Channel access token（长期）", LINE_CHANNEL_SECRET: "Channel secret",
  ZALO_APP_ID: "App ID", ZALO_APP_SECRET: "App secret", ZALO_OA_SECRET_KEY: "OA secret key", ZALO_REFRESH_TOKEN: "Refresh token",
  SLACK_BOT_TOKEN: "Bot User OAuth Token（xoxb- 开头）", SLACK_SIGNING_SECRET: "Signing Secret",
  TEAMS_APP_ID: "Microsoft App ID", TEAMS_APP_PASSWORD: "客户端密码", TEAMS_TENANT_ID: "租户 ID（本公司的目录 ID）",
};
const PLAIN_FIELDS = new Set(["DINGTALK_CLIENT_ID", "DINGTALK_ROBOT_CODE", "ZALO_APP_ID", "TEAMS_APP_ID", "TEAMS_TENANT_ID"]);

const box: CSSProperties = { background: "#fff", borderRadius: 20, width: "min(560px, calc(100vw - 32px))", maxHeight: "calc(100vh - 48px)",
  overflowY: "auto", padding: "22px 22px 18px", boxShadow: "0 18px 48px rgba(24,23,29,.16)", fontFamily: FONT, color: C.ink };
const btn = (primary: boolean, disabled = false): CSSProperties => ({ height: 36, padding: "0 16px", borderRadius: 10, fontSize: 14, fontFamily: "inherit",
  cursor: disabled ? "default" : "pointer", opacity: disabled ? 0.55 : 1, border: primary ? "none" : "1px solid #d9d5e3",
  background: primary ? C.acc : "#fff", color: primary ? "#fff" : "#2a2733" });
const inputCss: CSSProperties = { width: "100%", boxSizing: "border-box", height: 36, borderRadius: 10, border: `1px solid ${C.bd}`, padding: "0 10px",
  fontSize: 13.5, fontFamily: "inherit", color: C.ink, background: "#faf9fc" };

function fmtDate(ts?: number): string {
  if (!ts) return "";
  try { return new Date(ts * 1000).toLocaleString(); } catch { return ""; }
}

export function CredsConnectModal({ channel, onClose, onChange }: { channel: CredsKey; onClose: () => void; onChange?: () => void }) {
  useLang();
  const [opt, setOpt] = useState<any>(null);          // 读到的这一个通道
  const [err, setErr] = useState<any>(null);          // 读失败
  const [vals, setVals] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<any>(null);    // 保存结果
  const [editing, setEditing] = useState(false);
  const load = () => {
    setErr(null);
    b6Api.credsOptions().then((r: any) => {
      const c = (Array.isArray(r?.channels) ? r.channels : []).find((x: any) => x?.key === channel);
      if (!c) { const e: any = new Error("missing"); e.status = 404; throw e; }
      setOpt(c);
    }).catch((e: any) => setErr(e || {}));
  };
  useEffect(load, [channel]);
  const save = async () => {
    setBusy(true); setResult(null);
    try {
      const r = await b6Api.credsConnect(channel, vals);
      setResult(r);
      if (r?.status === "done") { setVals({}); setEditing(false); onChange?.(); load(); }
    } catch (e: any) {
      if (!e?.cancelled) setResult({ status: "error", detail: loadErrMsg(e) });
    } finally { setBusy(false); }
  };
  const disconnect = async () => {
    if (!(await uiConfirm(t("断开后，本机会删除这组凭证，这个渠道的消息不再由 AI 同事处理。确定断开吗？")))) return;
    setBusy(true);
    try { const r = await b6Api.credsDisconnect(channel); setResult({ status: "disconnected", note: r?.note }); onChange?.(); load(); }
    catch (e: any) { setResult({ status: "error", detail: loadErrMsg(e) }); }
    finally { setBusy(false); }
  };
  const conn = opt?.connection;
  const showForm = opt?.available && (!conn || editing);
  const missing = new Set<string>(Array.isArray(result?.fields) ? result.fields : []);
  return (
    <div role="dialog" aria-modal="true" onClick={(e) => { if (e.target === e.currentTarget && !busy) onClose(); }}
      style={{ position: "fixed", inset: 0, zIndex: 3000, background: "rgba(24,23,29,.28)", display: "flex", alignItems: "center", justifyContent: "center" }}>
      <div style={box}>
        <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", marginBottom: 12 }}>
          <div style={{ fontSize: 17, fontWeight: 600 }}>{t("连接")} {t(NAMES[channel])}</div>
          <button type="button" onClick={onClose} disabled={busy} aria-label={t("关闭")} style={{ ...btn(false), height: 30, padding: "0 10px" }}>{t("关闭")}</button>
        </div>
        {err ? (err.status === 404
          ? <div style={{ color: C.warn, fontSize: 13.5, padding: "8px 2px" }}>{t("需要先升级服务端，才能在这里接入这个渠道")}</div>
          : <LoadFail msg={loadErrMsg(err)} onRetry={load} />)
          : !opt ? <div style={{ color: C.ink3, fontSize: 13.5, padding: "8px 2px" }}>{t("正在读取…")}</div>
          : (<>
            {!opt.available && (
              <div style={{ color: opt.coming_soon ? C.ink2 : C.warn, fontSize: 13.5, padding: "6px 2px 10px" }}>{td(opt.unavailable_reason)}</div>
            )}
            {conn && !editing && (
              <div style={{ border: `1px solid ${C.bd}`, borderRadius: 14, padding: "12px 14px", marginBottom: 12 }}>
                <div style={{ color: C.ok, fontWeight: 600, fontSize: 14 }}>{t("已连接")}</div>
                {conn.connected_at ? <div style={{ color: C.ink3, fontSize: 12.5, marginTop: 4 }}>{t("连接时间")}：{fmtDate(conn.connected_at)}</div> : null}
                <div style={{ display: "flex", gap: 8, marginTop: 10, flexWrap: "wrap" }}>
                  <button type="button" style={btn(false, busy)} disabled={busy || !opt.available} onClick={() => { setEditing(true); setResult(null); }}>{t("重新填写")}</button>
                  <button type="button" style={btn(false, busy)} disabled={busy} onClick={disconnect}>{t("断开")}</button>
                </div>
              </div>
            )}
            {showForm && (<>
              <div style={{ fontSize: 13, color: C.ink2, marginBottom: 6 }}>{t("怎么开通")}</div>
              <ol style={{ margin: "0 0 12px", paddingLeft: 20, fontSize: 13.5, lineHeight: 1.7, color: C.ink }}>
                {STEPS[channel].map((s) => <li key={s}>{t(s)}</li>)}
              </ol>
              {opt.needs_callback && (
                <div style={{ border: `1px solid ${C.bd}`, borderRadius: 12, padding: "10px 12px", marginBottom: 12, fontSize: 13 }}>
                  <div style={{ color: C.ink2, marginBottom: 4 }}>{t("回调地址（复制到平台后台）")}</div>
                  {opt.callback_url ? (
                    <div style={{ display: "flex", gap: 8, alignItems: "center" }}>
                      <code style={{ flex: 1, minWidth: 0, overflowWrap: "anywhere", fontSize: 12.5 }}>{opt.callback_url}</code>
                      <button type="button" style={{ ...btn(false), height: 28, padding: "0 10px" }} onClick={() => { void copyText(opt.callback_url); }}>{t("复制")}</button>
                    </div>
                  ) : <div style={{ color: C.warn }}>{t("本机还没有公网地址（https），隧道配好后这里会显示回调地址")}</div>}
                </div>
              )}
              {(Array.isArray(opt.fields) ? opt.fields : []).map((f: any) => (
                <label key={f.name} style={{ display: "block", marginBottom: 10 }}>
                  <div style={{ fontSize: 13, color: missing.has(f.name) ? C.warn : C.ink2, marginBottom: 4 }}>
                    {t(FIELD_LABEL[f.name] || f.name)}{f.required ? "" : ` · ${t("可不填")}`}
                  </div>
                  <input style={{ ...inputCss, borderColor: missing.has(f.name) ? C.warn : C.bd }} autoComplete="off" spellCheck={false}
                    type={PLAIN_FIELDS.has(f.name) ? "text" : "password"} value={vals[f.name] || ""}
                    onChange={(e) => setVals({ ...vals, [f.name]: e.target.value })} />
                </label>
              ))}
              <div style={{ display: "flex", gap: 8, marginTop: 6, flexWrap: "wrap" }}>
                <button type="button" style={btn(true, busy)} disabled={busy} onClick={save}>{busy ? t("正在检查…") : t("保存并检查")}</button>
                {conn && <button type="button" style={btn(false, busy)} disabled={busy} onClick={() => { setEditing(false); setResult(null); }}>{t("取消")}</button>}
              </div>
            </>)}
            {result && (
              <div role="status" style={{ marginTop: 12, fontSize: 13.5, lineHeight: 1.6 }}>
                {result.status === "done" && (<>
                  <div style={{ color: C.ok, fontWeight: 600 }}>{t("已连接，凭证已加密保存在本机")}</div>
                  {result.note ? <div style={{ color: result.registered === false ? C.warn : C.ink2 }}>{td(result.note)}</div> : null}
                </>)}
                {result.status === "failed" && (<>
                  <div style={{ color: C.warn, fontWeight: 600 }}>{td(result.diagnosis?.reason || "")}</div>
                  <div style={{ color: C.ink2 }}>{td(result.diagnosis?.next || "")}</div>
                  {result.diagnosis?.code ? <div style={{ color: C.ink3, fontSize: 12 }}>{t("错误码")}：{result.diagnosis.code}</div> : null}
                </>)}
                {result.status === "disconnected" && <div style={{ color: C.ink2 }}>{td(result.note || "")}</div>}
                {result.status === "error" && <div style={{ color: C.warn }}>{result.detail ? td(result.detail) : t("没有保存成功，请稍后再试")}</div>}
              </div>
            )}
          </>)}
      </div>
    </div>
  );
}

/** 打开粘贴凭证接入（自带挂载点·关闭即卸载）。返回关闭函数。确定性动作：渠道卡「连接 / 设置」走这里，绝不交给 AI。 */
export function openCredsConnect(channel: CredsKey, opts: { onChange?: () => void; onClose?: () => void } = {}): () => void {
  if (typeof document === "undefined") return () => { /* SSR no-op */ };
  const host = document.createElement("div");
  host.setAttribute("data-qk-creds-connect", channel);
  document.body.appendChild(host);
  const root = createRoot(host);
  let closed = false;
  const close = () => {
    if (closed) return;
    closed = true;
    try { root.unmount(); } catch { /* ignore */ }
    host.remove();
    opts.onClose?.();
  };
  root.render(<CredsConnectModal channel={channel} onClose={close} onChange={opts.onChange} />);
  return close;
}
