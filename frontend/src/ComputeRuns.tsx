// 安全值守页 ›「计算记录」（只老板）。AI 同事在隔离计算环境里写程序算数的每一次运行：谁、什么时候、要算什么、结果怎样、
// 有没有涉及受管制品、出了几个文件。程序原文加密保存 30 天，只有老板能看，「查看程序」要再验一次身份（
// api.argusComputeCode 走 withReauth：428 → 弹框验身后重放）。页面规矩同安全值守页：查看类按钮全部确定性直读接口（绝不
// 交给 AI）；悬停不弹东西；程序原文原样显示（不翻译）。mine 模式＝「我的计算记录」（每个人看自己的·看原文同样要再验身）；
// 两种模式都能「存进算法库」（只认成功且存了原文的那次·名字在行内输入框里填·不用原生弹窗）；每行下面显示花费。
import { useCallback, useEffect, useState } from "react";
import { api } from "./api";
import { t, td, tKnown, useLang, tn } from "./i18n";
import { groupByDay, hm, QsDay, toDate } from "./listKit";
import { LoadFail, loadErrMsg } from "./panelState";   // 首屏占位 / 读不到如实说 + 重试 / 旧后端提示升级
import { QsBtn, QsCard, QsDot, QsPill, QsRow, QsSkelRow } from "./SysUI";

type Run = { run_id: string; at: number | null; user: string; agent: string; status: string; purpose: string; rx: boolean;
  names_available: boolean; outputs: { files?: Array<{ name: string; kind: string; hidden_cells?: number }>; withheld?: Array<{ name: string; why: string }>;
    cells_hidden?: number; explain?: string; source?: string; checks?: Array<{ kind: string; ok: boolean }>; compare?: { changed: boolean } }; static_hits: string[]; wall_ms: number; maxrss_mb: number; timed_out: boolean; has_code: boolean; code_len: number;
  cpu_ms?: number; points?: number; billed?: boolean };

// 每次花费（只许积分口径：积分 + 用时 / CPU / 内存这些算力数；私有化本机算力不扣积分）修复 R1：托管企业按算力计积分、不
// 足 1 分先累计（billed）——这时别显示「不扣积分」
export function costText(r: { wall_ms?: number; cpu_ms?: number; maxrss_mb?: number; points?: number; billed?: boolean }): string {
  const bits = [Number(r.points) > 0 ? `${r.points} ${t("积分")}` : (r.billed ? t("按用量计积分（不足 1 分先累计）") : t("不扣积分")),
    `${t("用时")} ${(Number(r.wall_ms || 0) / 1000).toFixed(1)} ${t("秒")}`];
  if (r.cpu_ms) bits.push(`CPU ${(Number(r.cpu_ms) / 1000).toFixed(1)} ${t("秒")}`);
  if (r.maxrss_mb) bits.push(`${t("内存")} ${r.maxrss_mb}MB`);
  return bits.join(" · ");
}

// 状态 → [界面文字, 圆点, 胶囊]
const STATUS: Record<string, [string, "ok" | "bad" | "off" | "wait", "ok" | "bad" | "off" | "acc"]> = {
  ok: ["已完成", "ok", "ok"], static_rejected: ["已拒绝运行", "bad", "bad"], timeout: ["超时停止", "wait", "acc"],
  error: ["程序报错", "wait", "acc"], memory: ["内存超限", "wait", "acc"], crashed: ["没算完", "off", "off"],
  unavailable: ["计算环境不可用", "off", "off"], rate_limited: ["超过次数上限", "off", "off"], disabled: ["开关关着", "off", "off"],
  no_capability: ["没有这项能力", "off", "off"], hosted: ["暂未开放", "off", "off"], syntax_error: ["程序有误", "off", "off"],
  unavailable_module: ["程序有误", "off", "off"],
};
const DEMO: Run[] = [{ run_id: "c_demo", at: Math.floor(Date.now() / 1000) - 1800, user: "Olivia Hayes", agent: "cockpit", status: "ok",
  purpose: "一层平面图 R1 按房间计数 + 红点图 + 坐标表", rx: false, names_available: true,
  outputs: { files: [{ name: "R1按房间计数.xlsx", kind: "table" }, { name: "R1红点标注图.png", kind: "image" }] },
  static_hits: [], wall_ms: 2600, maxrss_mb: 138, timed_out: false, has_code: false, code_len: 2400 }];

export default function ComputeRuns({ demo, notify, mine }: { demo?: boolean; notify: (m: string) => void; mine?: boolean }) {
  useLang();
  const [d, setD] = useState<any>(null);
  const [saving, setSaving] = useState("");        // 正在给哪一次填算法名
  const [algoName, setAlgoName] = useState("");
  const [open, setOpen] = useState("");
  const [code, setCode] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState("");
  const [ls, setLs] = useState<"loading" | "ok" | "old" | "err">(demo ? "ok" : "loading");
  const [err, setErr] = useState("");

  const load = useCallback(async () => {
    if (demo) { setD({ items: DEMO, retention_days: 30, encryption: true, enabled: true, installed: true }); setLs("ok"); return; }
    try { setD(mine ? await api.computeRunsMine(50) : await api.argusComputeRuns(50)); setLs("ok"); }
    catch (e: any) { setD(null); setLs(e?.status === 404 ? "old" : "err"); setErr(loadErrMsg(e)); }
  }, [demo, mine]);
  useEffect(() => { load(); }, [load]);

  const saveAlgo = async (r: Run) => {
    if (demo) { notify(t("演示模式下不会真的执行")); return; }
    if (!algoName.trim()) { notify(t("给这个算法起个名字（最多 40 个字）。")); return; }
    if (busy) return;
    setBusy(r.run_id);
    try {
      const g: any = await api.computeAlgoSave(r.run_id, algoName.trim());
      notify(`${t("已存进算法库")}：${g?.item?.name || algoName.trim()} v${g?.item?.version || 1}`);
      setSaving(""); setAlgoName("");
    } catch (e: any) {
      if (!e?.cancelled) notify(td(String(e?.detail || "")) || t("操作没成功，请稍后再试"));
    } finally { setBusy(""); }
  };

  const view = async (r: Run) => {
    if (open === r.run_id) { setOpen(""); return; }
    if (demo) { notify(t("演示模式下不会真的执行")); return; }
    if (code[r.run_id]) { setOpen(r.run_id); return; }
    if (busy) return;
    setBusy(r.run_id);
    try {
      const g: any = mine ? await api.computeRunCodeMine(r.run_id) : await api.argusComputeCode(r.run_id);
      setCode((c) => ({ ...c, [r.run_id]: String(g?.code || "") }));
      setOpen(r.run_id);
    } catch (e: any) {
      if (!e?.cancelled) notify(td(String(e?.detail || "")) || t("操作没成功，请稍后再试"));
    } finally { setBusy(""); }
  };

  const items: Run[] = d?.items || [];
  const days = Number(d?.retention_days || 30);
  return (
    <QsCard title={mine ? t("我的计算记录") : t("计算记录")}
      sub={`${mine ? t("你在对话里让 AI 同事写程序算数的记录；程序原文加密保存") : t("AI 同事在隔离环境里写程序算数的记录；程序原文加密保存")} ${tn(days, "天")}`}>
      {!mine && d && !d.installed && <div className="qs-note">{t("这台服务器还没装计算环境，AI 同事暂时不会写程序算数。")}</div>}
      {!mine && d && d.installed && !d.enabled && <div className="qs-note">{t("「写程序算数」总开关关着（在「员工与权限」的功能开关里）。")}</div>}
      {d && !d.encryption && <div className="qs-note">{t("这台服务器没开加密钥匙：只记录程序指纹，不保存程序原文。")}</div>}
      {ls === "loading" ? [0, 1].map((i) => <QsSkelRow key={i} i={i} />)
        : ls === "old" ? <div className="qs-note">{t("需要升级服务端后才能查看计算记录")}</div>
        : ls === "err" ? <LoadFail msg={err} onRetry={() => { setLs("loading"); void load(); }} color="var(--qs-warn)" />
        : !items.length ? <div className="qs-note">{t("还没有计算记录。")}</div>
        : groupByDay(items, (r) => r.at).map((g) => (
          <section key={g.key}>
            <QsDay label={g.label} n={g.rows.length} />
            {g.rows.map((r, i) => {
              const st = STATUS[r.status] || ["其它", "off", "off"];
              const nFiles = (r.outputs?.files || []).length;
              const bits = mine ? [hm(toDate(r.at)), t(st[0])] : [hm(toDate(r.at)), (demo ? tKnown(r.user) : r.user) || t("未知"), t(st[0])];   // E5-2：演示数据跟界面语言（只查词典·真实数据原样）
              if (nFiles) bits.push(`${nFiles} ${t("个文件")}`);
              if (r.rx) bits.push(t("涉及受管制品"));
              if (r.outputs?.cells_hidden) bits.push(`${t("已置空")} ${r.outputs.cells_hidden} ${t("处")}`);
              if ((r.outputs?.checks || []).length) bits.push((r.outputs?.checks || []).every((c) => c.ok) ? t("合计已核对") : t("合计没对上"));
              if (r.outputs?.compare) bits.push(r.outputs.compare.changed ? t("和上次比有变化") : t("和上次一样"));
              if ((r.static_hits || []).length && r.status === "static_rejected") bits.push(`${t("用了")} ${r.static_hits.slice(0, 3).join("、")}`);
              return (
                <QsRow key={r.run_id} i={i} first={i === 0} lead={<QsDot state={st[1]} />}
                  title={(demo ? tKnown(r.purpose) : r.purpose) || t("（没写用途）")} desc={bits.join(" · ")}
                  why={[r.outputs?.explain || "", r.status === "ok" || r.wall_ms ? costText(r) : ""].filter(Boolean).join(" · ") || undefined}
                  right={r.has_code
                    ? <span style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                      <QsBtn sm disabled={!!busy} onClick={() => view(r)}>{open === r.run_id ? t("收起") : t("查看程序")}</QsBtn>
                      {r.status === "ok" && <QsBtn sm disabled={!!busy} onClick={() => { setSaving(saving === r.run_id ? "" : r.run_id); setAlgoName(r.purpose.slice(0, 40)); }}>
                        {t("存进算法库")}</QsBtn>}
                    </span>
                    : <QsPill tone={st[2]}>{t(st[0])}</QsPill>}>
                  {saving === r.run_id && (
                    <div style={{ display: "flex", gap: 8, flexWrap: "wrap", padding: "8px 0 2px" }}>
                      <input className="qs-input" style={{ flex: "1 1 200px" }} value={algoName} maxLength={40}
                        placeholder={t("算法名字，例如：月度客户分层")} aria-label={t("算法名字")} onChange={(e) => setAlgoName(e.target.value)} />
                      <QsBtn sm kind="pri" disabled={!!busy} onClick={() => void saveAlgo(r)}>{t("保存")}</QsBtn>
                      <QsBtn sm disabled={!!busy} onClick={() => setSaving("")}>{t("取消")}</QsBtn>
                    </div>
                  )}
                  {open === r.run_id && (
                    <pre style={{ margin: "8px 0 2px", padding: "10px 12px", background: "#f7f6fa", borderRadius: 12, fontSize: 12,
                      lineHeight: 1.55, maxHeight: 360, overflow: "auto", whiteSpace: "pre", fontFamily: "ui-monospace, Menlo, Consolas, monospace" }}>
                      {code[r.run_id]}
                    </pre>
                  )}
                </QsRow>
              );
            })}
          </section>
        ))}
      <div className="qs-note">{t("查看程序原文要再验一次身份；满期自动删除，删除账户时连带删除。")}</div>
    </QsCard>
  );
}
