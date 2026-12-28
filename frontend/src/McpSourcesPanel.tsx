// 隔离与演练 ›「文件来源」（只老板）：NAS（WebDAV）/ SharePoint / 钉钉网盘的连接信息。只读：AI 同事只能列目录、按名字找、
// 看文件开头，不能改、删、传任何文件；只走各家官方接口。凭证配齐才点亮，密钥加密保存（保存、清除都要再验身）。连通情况
// 在「设置 › 已接入的 MCP」里看（同一个只读框架）。确认一律 uiConfirm。
import { useCallback, useEffect, useState } from "react";
import { uiConfirm } from "./confirm";
import { t, td, useLang } from "./i18n";
import { iso } from "./isolationApi";
import { LoadFail, loadErrMsg } from "./panelState";
import { QsBtn, QsCard, QsDot, QsPill, QsRow, QsSkelRow } from "./SysUI";

const FIELD: Record<string, string> = {
  url: "地址（如 https://nas.example.lan:5006/共享）", user: "用户名", password: "密码",
  tenant_id: "租户编号（Tenant ID）", client_id: "应用编号（Client ID）", client_secret: "应用密钥（Client Secret）",
  site_id: "站点编号（Site ID）", drive_id: "文档库编号（可不填）",
  app_key: "应用 AppKey", app_secret: "应用 AppSecret", space_id: "空间编号（spaceId）", union_id: "操作人编号（unionId）",
};
const HELP: Record<string, string> = {
  nas_webdav: "在 NAS 管理后台打开 WebDAV，建一个只读账号。用 SMB 挂载的 NAS 走「公司文件服务器」，不用填这里。",
  sharepoint: "企业管理员在微软 Entra ID 里注册一个应用，只给只读权限（Sites.Read.All 或 Sites.Selected），把编号和密钥填进来。",
  dingtalk_drive: "在钉钉开放平台建一个企业内部应用，只开通存储只读权限；操作人编号决定能看到哪些文件。",
};
const inp = { width: "100%", boxSizing: "border-box" as const, height: 32, borderRadius: 8, border: "1px solid #d9d5e3", padding: "0 10px", fontFamily: "inherit", fontSize: 13 };

export default function McpSourcesPanel({ demo, notify }: { demo?: boolean; notify: (m: string) => void }) {
  useLang();
  const [d, setD] = useState<any>(null);
  const [ls, setLs] = useState<"loading" | "ok" | "old" | "err">(demo ? "ok" : "loading");
  const [err, setErr] = useState("");
  const [open, setOpen] = useState("");
  const [form, setForm] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState(false);
  const load = useCallback(async () => {
    if (demo) { setD({ items: [], encryption: true }); setLs("ok"); return; }
    try { setD(await iso.mcpSources()); setLs("ok"); } catch (e: any) { setLs(e?.status === 404 ? "old" : "err"); setErr(loadErrMsg(e)); }
  }, [demo]);
  useEffect(() => { load(); }, [load]);
  const save = async (kind: string) => {
    if (busy) return;
    setBusy(true);
    try { await iso.mcpSourceSave(kind, form); notify(t("已保存")); setOpen(""); setForm({}); await load(); }
    catch (e: any) { if (!e?.cancelled) notify(td(String(e?.detail || "")) || t("操作没成功，请稍后再试")); }
    finally { setBusy(false); }
  };
  const clear = async (kind: string) => {
    if (!(await uiConfirm(t("清掉这个文件来源的连接信息？AI 同事之后就读不到它了。")))) return;
    try { await iso.mcpSourceClear(kind); await load(); } catch (e: any) { if (!e?.cancelled) notify(td(String(e?.detail || "")) || t("操作没成功，请稍后再试")); }
  };
  return (
    <QsCard title={t("文件来源")} sub={t("让 AI 同事只读地查公司 NAS、SharePoint、钉钉网盘里的文件")}>
      {ls === "loading" ? <QsSkelRow i={0} />
        : ls === "old" ? <div className="qs-note">{t("需要升级服务端后才能使用这个功能")}</div>
        : ls === "err" ? <LoadFail msg={err} onRetry={() => { setLs("loading"); void load(); }} color="var(--qs-warn)" />
        : (<>
          <div className="qs-note">{t("只读：AI 同事只能列目录、按名字找、看文件开头，不能改、删、传任何文件。只有老板和经理能让 AI 用。连通情况在「设置 › 已接入的 MCP」里看。")}</div>
          {d && !d.encryption && <div className="qs-note">{t("这台服务器没开加密钥匙，连接密码不能保存（请先请服务方配好加密钥匙）")}</div>}
          {(d?.items || []).map((x: any, i: number) => (
            <div key={x.kind}>
              <QsRow i={i} first={i === 0} lead={<QsDot state={x.configured ? "ok" : "off"} />}
                title={<>{t(x.label)}<span style={{ marginLeft: 8 }}><QsPill tone={x.configured ? "ok" : "off"}>{t(x.configured ? "已填写" : "没开通")}</QsPill></span></>}
                desc={td(HELP[x.kind] || "")}
                right={<div style={{ display: "flex", gap: 6 }}>
                  <QsBtn sm onClick={() => { setOpen(open === x.kind ? "" : x.kind); setForm({}); }}>{t(x.configured ? "重新填写" : "填写")}</QsBtn>
                  {x.configured && <QsBtn sm onClick={() => clear(x.kind)}>{t("清除")}</QsBtn>}
                </div>} />
              {open === x.kind && <div style={{ display: "grid", gap: 8, padding: "6px 0 12px" }}>
                {[...x.fields.public, ...x.fields.secret].map((f: string) => (
                  <label key={f} style={{ fontSize: 12.5, color: "#6b6878" }}>{t(FIELD[f] || f)}
                    <input style={inp} type={x.fields.secret.includes(f) ? "password" : "text"} autoComplete="off" value={form[f] || ""}
                      onChange={(e) => setForm({ ...form, [f]: e.target.value })} />
                  </label>
                ))}
                <div><QsBtn kind="pri" disabled={busy} onClick={() => save(x.kind)}>{t("保存")}</QsBtn></div>
              </div>}
            </div>
          ))}
        </>)}
    </QsCard>
  );
}
