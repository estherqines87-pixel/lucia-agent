// 对话中枢「最近 7 天上传的文件」：对话里上传的原件加密保存 7 天，只有上传者本人能看到（后端 shared/upload_vault）。列
// 表（文件名 · 大小 · 剩几天）+「重新读取」（按现在的读取能力重读一遍，交回对话中枢作为新一条消息发进当前对话）+「删除」
// （要确认）。确定性：只调列表 / 重读 / 删除三个接口，不发对话、不调 AI；重读的结果由调用方（新旧两个对话中枢）随消息发
// 出。新旧外壳共用这一个弹层（命令式 mountOverlay·与合规文档 / 打开微信说明同一套 SysUI 组件），两边各只加一个入口按钮。
// 旧后端没有这组接口（404）原来显示英文「Not Found」→ 提示升级服务端；共享账号（personal:false）说清要用个人账号。
import { useCallback, useEffect, useState } from "react";
import { api } from "./api";
import { uiConfirm } from "./confirm";
import { t, td, tf, useLang } from "./i18n";
import { hm, RecList, toDate } from "./listKit";
import { loadErrMsg } from "./panelState";
import { QsBtn, QsIcon, QsModal, QsSkelRow, QsX, mountOverlay } from "./SysUI";

export type VaultFile = {
  id: string; name: string; size: number; mime: string;
  created_at: string; expires_at: string; days_left: number; readable: boolean;
};

export function fmtSize(n: number): string {
  const v = Number(n) || 0;
  if (v < 1024) return `${v} B`;
  if (v < 1024 * 1024) return `${(v / 1024).toFixed(v < 10 * 1024 ? 1 : 0)} KB`;
  if (v < 1024 * 1024 * 1024) return `${(v / 1024 / 1024).toFixed(v < 10 * 1024 * 1024 ? 1 : 0)} MB`;
  return `${(v / 1024 / 1024 / 1024).toFixed(1)} GB`;
}

/** 上传 / 重读返回的附件里有没有「已留存」标记（有 → 消息里加一句不打扰的提示）。 */
export const anyKept = (items: any[]): boolean => (items || []).some((x) => !!x?.vault?.id);

function VaultSheet({ onClose, onReread }: { onClose: () => void; onReread: (item: any) => void }) {
  useLang();
  const [loading, setLoading] = useState(true);
  const [enabled, setEnabled] = useState(true);
  const [personal, setPersonal] = useState(true);
  const [old, setOld] = useState(false);
  const [files, setFiles] = useState<VaultFile[]>([]);
  const [err, setErr] = useState("");
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState("");   // 正在重读 / 删除的那一份（同一时刻只办一份）
  const load = useCallback(async () => {
    setLoading(true); setErr(""); setOld(false);
    try {
      const r = await api.uploadVaultList();
      setEnabled(!!r?.enabled);
      setPersonal(r?.personal !== false);
      setFiles(Array.isArray(r?.files) ? r.files : []);
    } catch (e: any) {
      if (e?.status === 404) setOld(true);
      else { const m = loadErrMsg(e); setErr(m ? td(m) : t("暂时读不到列表，请稍后再试")); }
    }
    setLoading(false);
  }, []);
  useEffect(() => { void load(); }, [load]);
  const drop = (id: string) => setFiles((fs) => fs.filter((x) => x.id !== id));

  const reread = async (f: VaultFile) => {
    if (busy) return;
    setBusy(f.id); setNote("");
    try {
      const item = await api.uploadVaultReread(f.id);
      onClose();
      onReread(item);
    } catch (e: any) {
      if (e?.status === 404 || e?.status === 410) drop(f.id);   // 已到期 / 解不开（后端已当场清理）→ 从列表拿掉
      setNote(e?.status === 402 ? t("积分不足，请到「我的积分」充值后再试") : td(e?.detail || t("没读出来，请稍后再试")));
    }
    setBusy("");
  };
  const del = async (f: VaultFile) => {
    if (busy) return;
    const label = f.readable && f.name ? f.name : t("这份文件");
    if (!(await uiConfirm(tf("删除「{x}」？删除后无法恢复。", { x: label })))) return;
    setBusy(f.id); setNote("");
    try {
      await api.uploadVaultDelete(f.id);
      drop(f.id);
    } catch (e: any) {
      if (e?.status === 404) drop(f.id);   // 已经不在了（到期 / 另一处刚删）= 目的达到
      else setNote(td(e?.detail || t("删除失败，请稍后再试")));
    }
    setBusy("");
  };

  return (
    <QsModal onClose={onClose} width={580} label={t("最近 7 天上传的文件")}>
      <div className="qs-modal-hd" style={{ borderBottom: "1px solid var(--qs-line)" }}>
        <span className="qs-glyph" style={{ width: 40, height: 40, borderRadius: 10 }}><QsIcon name="lock" size={20} /></span>
        <div style={{ flex: 1, minWidth: 0 }}>
          <div style={{ fontSize: 17, fontWeight: 600, lineHeight: "24px" }}>{t("最近 7 天上传的文件")}</div>
          <div style={{ fontSize: 13, color: "var(--qs-ink3)", marginTop: 2 }}>{t("原件加密保存 7 天，只有你能看到，到期自动删除")}</div>
        </div>
        <QsX onClick={onClose} />
      </div>
      <div className="qs-modal-bd" style={{ paddingTop: 6, paddingBottom: 14, minHeight: 120 }}>
        {!!note && <div className="qs-row-why" role="status" style={{ padding: "8px 0 2px" }}>{note}</div>}
        {loading ? [0, 1, 2].map((i) => <QsSkelRow key={i} i={i} />)
          : err ? (
            <div style={{ padding: "18px 0", display: "flex", alignItems: "center", gap: 12 }}>
              <span className="qs-row-why" style={{ flex: 1 }}>{err}</span>
              <QsBtn sm icon="refresh" onClick={() => void load()}>{t("重试")}</QsBtn>
            </div>
          ) : old ? (
            <div className="qs-row-desc" style={{ padding: "18px 0" }}>{t("需要升级服务端后才能查看最近上传的文件")}</div>
          ) : !personal ? (
            <div className="qs-row-desc" style={{ padding: "18px 0" }}>{t("请使用个人账号登录后再查看")}</div>
          ) : !enabled && !files.length ? (
            <div className="qs-row-desc" style={{ padding: "18px 0" }}>{t("这台服务器暂未开启原件保存，上传的文件只读取一次、不保存")}</div>
          ) : (
            <RecList<VaultFile> items={files} ts={(f) => f.created_at}
              empty={<div className="qs-row-desc" style={{ padding: "18px 0" }}>{t("最近 7 天没有上传过文件")}</div>}
              row={(f, i, first) => (
                <div key={f.id} data-vault={f.id} className={`qs-row qs-in${first ? " first" : ""}`} style={{ ["--i" as any]: Math.min(10, i), alignItems: "center" }}>
                  <span className="qs-glyph" style={{ flex: "0 0 auto" }}><QsIcon name="report" /></span>
                  <div className="qs-row-main">
                    <div className="qs-row-tt">
                      <span style={{ minWidth: 0, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap", maxWidth: "100%" }}
                        title={f.readable ? f.name : undefined}>{f.readable ? f.name : t("这份文件已无法读取")}</span>
                    </div>
                    <div className="qs-row-desc">
                      {fmtSize(f.size)} · {hm(toDate(f.created_at))} · {f.readable ? tf("剩 {n} 天", { n: f.days_left }) : t("已无法读取")}
                    </div>
                  </div>
                  <div className="qs-row-r">
                    {f.readable && (
                      <QsBtn sm onClick={() => void reread(f)} disabled={!!busy}>{busy === f.id ? t("读取中…") : t("重新读取")}</QsBtn>
                    )}
                    <QsBtn sm kind="danger" onClick={() => void del(f)} disabled={!!busy}>{t("删除")}</QsBtn>
                  </div>
                </div>
              )} />
          )}
      </div>
    </QsModal>
  );
}

/** 打开「最近 7 天上传的文件」。onReread 收到重读结果（与上传返回的单个附件同形状），由对话中枢随新一条消息发出。 */
export function openUploadVault(onReread: (item: any) => void): void {
  mountOverlay((close) => <VaultSheet onClose={close} onReread={onReread} />);
}
