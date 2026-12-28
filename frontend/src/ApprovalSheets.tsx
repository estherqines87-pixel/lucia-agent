// 审批记录 / 审批单详情。原来经营概览「待我审批」卡：右上「历史记录」= run("把最近的审批记录汇总给我")、点一行 = run("
// 审批单 #N 的详情讲给我听")——两处都是**查看已有数据**却交给 AI 现编（导航/查看类按钮绝不丢给 AI·AI 没余额时还会回「维
// 护升级」）。现在=直接读 GET /api/dashboard/approvals?all=1（含近期已决）确定性渲染；批/驳按钮仍在原行上，这里只看不动。
// 列表页统一做法（这里是范例）：按天分组（今天/昨天/10月8日 周三·行内只留时分）、【改价】这类前缀做成类型标签、发起同事
// 用头像、顶部按状态筛选（带数量·分段滑块）、单号退到说明行末尾、可点的行右侧有箭头；机器编号（飞书 ou_…）一律不显示。
// 「已批准」按续办结果分开写（已办好 / 已开始办 / 未执行需重发 / 执行失败 / 已过期）；详情时间按本地时区；详情读全文（
// GET approvals/detail/N）·价格导入 / 改价单把明细列出来；提交人查不到名字显示「某员工」（不露手机号/编号）。
import { useEffect, useState } from "react";
import { api } from "./api";
import { t, td, useLang, tn } from "./i18n";
import { curText, moneySym, useCurrency } from "./money";   // E4-2 企业本币：价格明细的符号 + 演示单里写死的「¥」
import { dayLabel, hm, person, splitKind, toDate } from "./listKit";
import { agentDisplay } from "./notifyFormat";
import AgentPixel, { agentPixelName } from "./AgentPixel";
import SegSlide from "./SegSlide";
import { QsBtn, QsIcon, QsModal, QsPill, QsRow, QsSkelRow, QsX, mountOverlay } from "./SysUI";

type Tone = "ok" | "bad" | "off" | "acc";
const ST: Record<string, [string, Tone]> = {
  PENDING: ["待审批", "acc"], APPROVED: ["已批准", "ok"], CONSUMED: ["已批准", "ok"], REJECTED: ["已驳回", "bad"], EXPIRED: ["已过期", "off"],
};
// 已批准的单按续办结果分开写（后端 outcome：done/started/unknown/not_run/failed/expired/again；unknown=续办时同事那边出
// 错 / 断线、单子已核销（可能办了一半）——别标成「执行失败」引人重发：again=批准后接着办时同事那边又提交了一张待批单（工
// 具层按自己的规则还要再审一次）——原来这里没登记 → 只显示「已批准」，看着像办完了；现在如实写「还要再批一次」（新单批准
// 后系统自动接着办）
export const OUTCOME: Record<string, [string, Tone]> = {
  done: ["已批准 · 已办好", "ok"], started: ["已批准 · 已开始办", "acc"], unknown: ["已批准 · 结果待确认", "acc"],
  not_run: ["已批准 · 未执行（需重发）", "bad"], failed: ["已批准 · 执行失败", "bad"], expired: ["已批准 · 已过期", "off"],
  again: ["已批准 · 还要再批一次", "acc"],
};
/** 两天内批准、但接着办时还要再批一次的单（老面板「待我审批」下面那几行用·与审批记录同一个判定）。 */
export function againRows(items: any[] | null | undefined, now: number = Date.now()): any[] {
  return (Array.isArray(items) ? items : []).filter((a: any) => {
    if (!((a?.status === "APPROVED" || a?.status === "CONSUMED") && String(a?.outcome || "") === "again")) return false;
    const at = Date.parse(String(a?.decided_at || ""));
    return !Number.isFinite(at) || now - at < 48 * 3600 * 1000;
  }).slice(0, 3);
}
export function statusLabel(it: any): [string, Tone] {
  const st = String(it?.status || "PENDING");
  if ((st === "APPROVED" || st === "CONSUMED") && OUTCOME[String(it?.outcome || "")]) return OUTCOME[String(it.outcome)];
  return ST[st] || [st, "off"];
}
const DEMO = [
  { ticket: 34, status: "PENDING", agent: "content_pub", task: "对外发布短视频「新品上架：30 秒看懂使用方法」到 抖音、小红书", reason: "对外发布须老板确认", requester: "Olivia Hayes", created_at: "2026-10-11T09:30:00", decided_by: "", comment: "" },
  { ticket: 33, status: "PENDING", agent: "client", task: "示例赠品申请（返点类需审批）", reason: "返点类需审批", requester: "Olivia Hayes", created_at: "2026-10-11T09:12:00", decided_by: "", comment: "" },
  { ticket: 32, status: "PENDING", agent: "sales", task: "Harbor Mart 组合方案 ¥15.8万（超大额线）", reason: "超大额", requester: "Noah Bennett", created_at: "2026-10-11T08:40:00", decided_by: "", comment: "" },
  { ticket: 31, status: "CONSUMED", outcome: "done", agent: "sales", task: "样本连锁年度协议价续签", reason: "协议价变更", requester: "Mia Foster", created_at: "2026-10-10T16:05:00", decided_at: "2026-10-10T16:30:00", decided_by: "老板", comment: "按去年条件续" },
  { ticket: 30, status: "REJECTED", agent: "client", task: "演示实业额外账期 90 天", reason: "账期超标", requester: "Olivia Hayes", created_at: "2026-10-09T11:20:00", decided_at: "2026-10-09T13:02:00", decided_by: "老板", comment: "最多 60 天" },
];
const pad2 = (n: number) => String(n).padStart(2, "0");
// 后端给的是带时区的 ISO 时间（UTC）——按本地时区显示（原来直接切字符串=差 8 小时）
const when = (iso: unknown): string => {
  const d = toDate(iso);
  return d ? `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())} ${hm(d)}` : "—";
};
// 提交人查不到名字（手机号 / 编号 / 通道身份）→「某员工」（后端只给 requester_masked，不给原值）
const norm = (it: any) => ({ ...it, requester: it?.requester || (it?.requester_masked ? "某员工" : "") });
export { person, splitKind, dayLabel } from "./listKit";
type Flt = "all" | "PENDING" | "OK" | "REJECTED";
// 内容中心：对外发布单（agent=content_pub）只能在内容中心「预览并确认」里批准——详情里给「去预览」（确定性跳页·2.0 外壳登记处理函数）
let _onPreview: ((it: any) => void) | null = null;
export function setApprovalPreviewHandler(fn: ((it: any) => void) | null): void { _onPreview = fn; }
const canPreview = (it: any) => String(it?.agent || "") === "content_pub" && String(it?.status || "PENDING") === "PENDING" && !!_onPreview;
const inFlt = (st: string, f: Flt) => f === "all" || (f === "OK" ? st === "APPROVED" || st === "CONSUMED" : st === f);

const ACT: Record<string, string> = { new_product: "新产品", update: "改价", error: "有错误" };
const PST: Record<string, string> = { on_sale: "恢复在售", off_shelf: "临时下架", discontinued: "停售" };
const money = (v: unknown) => (v == null || v === "" ? "—" : `${moneySym()}${v}`);   // E4-2：符号跟企业本币（人民币 = 改前「¥」）

// 结构化单的明细（价格导入 / 改价 / 对外发布）：受管制品类后端已不给价格，这里只标「受管制」
export function PayloadView({ d }: { d: any }) {   // 手机版审批「看明细」同一份显示
  useLang();
  useCurrency();
  if (!d || typeof d !== "object") return null;
  const box = { marginTop: 10, padding: "10px 12px", borderRadius: 10, background: "var(--qs-soft, #f7f6fa)", fontSize: 13, lineHeight: 1.6 } as const;
  if (d.kind === "import_commit") {
    const rows: any[] = Array.isArray(d.rows) ? d.rows : [];
    return (<div style={box}>
      <div style={{ fontWeight: 600, marginBottom: 6 }}>{t("导入明细")} · {td(String(d.filename || ""))} · {d.total} {t("行")}{d.total > rows.length ? ` · ${t("只列前")} ${rows.length} ${t("行")}` : ""}</div>
      <div style={{ maxHeight: 260, overflow: "auto" }}>
        {rows.map((r, i) => (
          <div key={i} style={{ display: "flex", gap: 8, padding: "4px 0", borderTop: i ? "1px solid var(--qs-line)" : undefined }}>
            <span style={{ flex: "1 1 40%", minWidth: 0 }}>{td(String(r.product || r.product_id || ""))}<span style={{ color: "var(--qs-ink3)" }}> · {t(ACT[String(r.action)] || "改价")}</span></span>
            <span style={{ flex: "1 1 60%", color: "var(--qs-ink2)" }}>{r.sensitive ? t("受管制品类·价格不显示")
              : `${t("出厂")} ${money(r.factory)} · ${t("批发")} ${money(r.wholesale)} · ${t("零售")} ${money(r.retail)} · ${t("会员")} ${money(r.vip)}`}
              {r.from ? ` · ${t("生效")} ${r.from}` : ""}{r.note ? ` · ${td(String(r.note))}` : ""}</span>
          </div>
        ))}
      </div>
    </div>);
  }
  const line = d.kind === "status" ? `${t("产品")} ${d.product_id} → ${t(PST[String(d.status)] || String(d.status || ""))}${d.until ? ` · ${t("至")} ${d.until}` : ""}`
    : d.kind === "cancel_promo" ? `${t("结束活动价")} · ${t("产品")} ${d.product_id}`
      : d.kind === "import_undo" ? `${t("撤销导入批次")} #${d.batch_id}`
        : d.kind === "content" ? `${t("发布到")}：${(d.channels || []).map((c: string) => td(c)).join("、") || "—"}` : "";
  if (!line && !d.exec_error) return null;
  return (<div style={box}>{line}{d.exec_error ? <div style={{ color: "var(--qs-bad, #c2410c)" }}>{t("执行失败")}：{td(String(d.exec_error))}</div> : null}</div>);
}

// 组织架构：按上级逐级走的单——每一级谁、结果、实际点的人、时间（老板层显示「老板」；不带任何账号）
const STEP_DECISION: Record<string, [string, Tone]> = {
  forwarded: ["已同意并上送", "ok"], approved: ["已批准", "ok"], rejected: ["已驳回", "bad"], skipped: ["未轮到 · 已跳过", "off"],
  reassigned: ["已改派", "off"], timeout_up: ["超时自动上送", "off"], auto_quota: ["额度内自动通过", "ok"],
};
export function StepsTimeline({ steps }: { steps: any[] }) {
  useLang();
  if (!Array.isArray(steps) || !steps.length) return null;
  const cur = steps.find((s) => s?.decision === "pending");
  return (
    <div style={{ margin: "10px 0 4px", padding: "10px 12px", borderRadius: 10, background: "var(--qs-soft, #f7f6fa)" }}>
      <div style={{ fontWeight: 600, fontSize: 13.5, marginBottom: 6 }}>{t("逐级审批")}</div>
      {steps.map((s, i) => {
        const pending = s?.decision === "pending";
        const [lb, tone]: [string, Tone] = pending ? (s === cur ? ["当前这一级", "acc"] : ["未轮到", "off"])
          : (STEP_DECISION[String(s?.decision)] || [String(s?.decision || ""), "off"]);
        const by = s?.acting && s.acting !== s.approver ? `${t("实际处理")}：${td(person(s.acting))}` : "";
        const at = when(s?.decided_at || (pending ? s?.started_at : "")).replace("—", "");
        return (
          <div key={`${s?.step}-${i}`} style={{ display: "flex", gap: 10, alignItems: "flex-start", padding: "6px 0", borderTop: i ? "1px solid var(--qs-line)" : undefined }}>
            <span style={{ width: 22, height: 22, flex: "0 0 auto", borderRadius: 11, fontSize: 12, lineHeight: "22px", textAlign: "center",
              background: pending && s === cur ? "var(--qs-acc, #6d28d9)" : "#e9e7ef", color: pending && s === cur ? "#fff" : "var(--qs-ink2)" }}>{i + 1}</span>
            <span style={{ flex: 1, minWidth: 0, fontSize: 13.5 }}>
              <span style={{ fontWeight: 500 }}>{s?.boss_layer ? t("老板") : td(person(s?.approver)) || "—"}</span>
              {by ? <span style={{ color: "var(--qs-ink3)" }}> · {by}</span> : null}
              {at ? <span style={{ color: "var(--qs-ink3)" }}> · {at}</span> : null}
              {s?.comment ? <div style={{ color: "var(--qs-ink2)", fontSize: 12.5 }}>{td(String(s.comment))}</div> : null}
            </span>
            <QsPill tone={tone}>{t(lb)}</QsPill>
          </div>
        );
      })}
    </div>
  );
}

function Detail({ it: it0 }: { it: any }) {
  useLang();
  useCurrency();
  const dm = (s: string) => (it0?.demo === true || DEMO.includes(it0) ? curText(s) : s);   // 只换演示单（翻译之后）；真实单子原文不动
  const [full, setFull] = useState<any>(null);
  useEffect(() => {   // 读全文与明细（列表只带前 200 字）；旧后端没有这个端点 → 静默用列表里的
    let alive = true;
    if (!it0?.ticket || it0?.demo === true || DEMO.includes(it0)) return;   // 演示数据不发请求
    api.approvalDetail(Number(it0.ticket)).then((r: any) => { if (alive && r && r.ticket) setFull(r); }).catch(() => { /* 用列表数据 */ });
    return () => { alive = false; };
  }, [it0?.ticket]);
  const it = norm(full ? { ...it0, ...full } : it0);
  const [label, tone] = statusLabel(it);
  const rows: Array<[string, string]> = [
    ["发起同事", t(agentDisplay(String(it.agent || "")))], ["提交人", td(person(it.requester)) || "—"], ["提交时间", when(it.created_at)],
    ["需审批原因", td(String(it.reason || "—"))], ["批复人", td(person(it.decided_by)) || "—"], ["批复时间", when(it.decided_at)],
    ["批复意见", td(String(it.comment || "—"))],
  ];
  return (<>
    <div style={{ fontSize: 14.5, lineHeight: 1.65, padding: "4px 0 10px", display: "flex", gap: 8, alignItems: "flex-start" }}>
      <QsPill tone={tone}>{t(label)}</QsPill><span style={{ whiteSpace: "pre-wrap", wordBreak: "break-word" }}>{dm(td(String(it.task || it.reason || "")))}</span>
    </div>
    <PayloadView d={it.detail} />
    <StepsTimeline steps={it.steps} />
    {rows.map(([k, v], i) => (
      <div key={k} className="qs-row" style={{ borderTop: i ? undefined : "1px solid var(--qs-line)" }}>
        <span style={{ width: 96, flex: "0 0 auto", fontSize: 13.5, color: "var(--qs-ink3)" }}>{t(k)}</span>
        <span style={{ flex: 1, minWidth: 0, fontSize: 14 }}>{v}</span>
      </div>
    ))}
  </>);
}

function DetailSheet({ it, onClose }: { it: any; onClose: () => void }) {
  useLang();
  return (
    <QsModal onClose={onClose} width={560} label={`${t("审批单")} #${it.ticket}`}>
      <div className="qs-modal-hd">
        <span className="qs-glyph" style={{ width: 40, height: 40, borderRadius: 10 }}><QsIcon name="approve" size={20} /></span>
        <div style={{ flex: 1, minWidth: 0, fontSize: 16, fontWeight: 600, lineHeight: "40px" }}>{t("审批单")} #{it.ticket}</div>
        <QsX onClick={onClose} />
      </div>
      <div className="qs-modal-bd" style={{ paddingBottom: 14 }}><Detail it={it} /></div>
      <div className="qs-modal-ft" style={{ justifyContent: "flex-end" }}>
        {canPreview(it) ? <><QsBtn onClick={onClose}>{t("关闭")}</QsBtn><QsBtn kind="pri" onClick={() => { onClose(); _onPreview?.(it); }}>{t("去预览")}</QsBtn></>
          : <QsBtn kind="pri" onClick={onClose}>{t("完成")}</QsBtn>}
      </div>
    </QsModal>
  );
}

function HistorySheet({ demo, onClose }: { demo: boolean; onClose: () => void }) {
  useLang();
  useCurrency();
  const [items, setItems] = useState<any[] | null>(demo ? DEMO.map((x) => ({ ...norm(x), demo: true })) : null);
  const [err, setErr] = useState(false);
  const [open, setOpen] = useState<any>(null);
  const [flt, setFlt] = useState<Flt>("all");
  useEffect(() => {
    if (demo) return;
    let alive = true;
    api.approvalsList(1).then((r: any) => { if (alive) setItems(Array.isArray(r?.items) ? r.items.map(norm) : []); })
      .catch(() => { if (alive) { setErr(true); setItems([]); } });
    return () => { alive = false; };
  }, [demo]);
  const all = items || [];
  // 筛选与计数用同一个判定、同一批行（后端列表与计数也是同一批）——数字对得上
  const n = (f: Flt) => all.filter((it) => inFlt(String(it.status || "PENDING"), f)).length;
  const opts = ([["all", "全部"], ["PENDING", "待审批"], ["OK", "已批准"], ["REJECTED", "已驳回"]] as Array<[Flt, string]>)
    .filter(([k]) => k === "all" || n(k) > 0)
    .map(([k, lb]): [Flt, string] => [k, `${t(lb)} ${n(k)}`]);
  // 按天分组（保持后端给的新→旧顺序）
  const groups: Array<{ key: string; label: string; rows: any[] }> = [];
  all.filter((it) => inFlt(String(it.status || "PENDING"), flt)).forEach((it) => {
    const d = toDate(it.created_at), key = d ? d.toDateString() : "—";
    const g = groups[groups.length - 1];
    if (g && g.key === key) g.rows.push(it); else groups.push({ key, label: dayLabel(d), rows: [it] });
  });
  let seq = 0;
  return (
    <QsModal onClose={onClose} width={640} label={t("审批记录")}>
      <div className="qs-modal-hd" style={{ paddingBottom: 12 }}>
        <span className="qs-glyph" style={{ width: 40, height: 40, borderRadius: 10 }}><QsIcon name="approve" size={20} /></span>
        <div style={{ flex: 1, minWidth: 0 }}>
          <div style={{ fontSize: 16, fontWeight: 600, lineHeight: "22px" }}>{t("审批记录")}</div>
          <div style={{ fontSize: 13, color: "var(--qs-ink3)", marginTop: 3 }}>{open ? `${t("审批单")} #${open.ticket}` : t("近期全部审批单（含已批准与已驳回）")}</div>
        </div>
        <QsX onClick={onClose} />
      </div>
      {!open && all.length > 1 && opts.length > 2 && (
        <div className="qs-apf"><SegSlide size="sm" value={flt} options={opts} onChange={setFlt} label={t("按状态筛选")} /></div>
      )}
      <div className="qs-modal-bd" style={{ borderTop: "1px solid var(--qs-line)", minHeight: !open && all.length > 4 ? "min(460px, 56vh)" : undefined }}>
        {open ? (<div className="qs-in" key={`d${open.ticket}`}>
          <div style={{ padding: "12px 0 4px", display: "flex", gap: 8 }}><QsBtn sm onClick={() => setOpen(null)}>{t("返回列表")}</QsBtn>
            {canPreview(open) && <QsBtn sm kind="pri" onClick={() => { const it0 = open; onClose(); _onPreview?.(it0); }}>{t("去预览")}</QsBtn>}</div>
          <Detail it={open} />
        </div>) : items == null ? [0, 1, 2, 3].map((i) => <QsSkelRow key={i} i={i} />)
          : !items.length ? <div className="qs-note" style={{ padding: "18px 0" }}>{err ? t("暂时取不到，稍后再看") : t("暂无审批记录")}</div>
            : groups.map((g) => (
              <section key={g.key + flt} className="qs-day-grp">
                <div className="qs-day"><b>{g.label}</b><span>{tn(g.rows.length, "项")}</span></div>
                {g.rows.map((it: any, k: number) => {
                  const [label, tone] = statusLabel(it);
                  const [kind, body] = splitKind(it.demo === true ? curText(td(String(it.task || it.reason || ""))) : td(String(it.task || it.reason || "")));
                  const who = agentDisplay(String(it.agent || "")), rq = person(it.requester);
                  return <QsRow key={it.ticket} i={seq++} first={k === 0} onClick={() => setOpen(it)} go
                    lead={agentPixelName(who) ? <AgentPixel agent={who} size={30} seed={it.ticket} style={{ marginTop: 1 }} />   // 发起同事=像素动态头像
                      : <span className="qs-ava" aria-hidden="true">{Array.from(t(who))[0]}</span>   // E5-2：英 / 马界面取译名首字（原来取中文首字「内」）
                    }
                    title={<span className="qs-ap-tt">{kind && <span className="qs-kind">{t(kind)}</span>}<span>{body}</span></span>}
                    desc={[t(who), rq ? `${t("提交人")} ${td(rq)}` : "", hm(toDate(it.created_at)), `#${it.ticket}`].filter(Boolean).join(" · ")}
                    right={<QsPill tone={tone}>{t(label)}</QsPill>} />;
                })}
              </section>
            ))}
        <div style={{ height: 8 }} />
      </div>
    </QsModal>
  );
}

export function openApprovalHistory(demo: boolean): void {
  mountOverlay((close) => <HistorySheet demo={demo} onClose={close} />);
}
export function openApprovalDetail(it: any): void {
  mountOverlay((close) => <DetailSheet it={it} onClose={close} />);
}
export const DEMO_APPROVALS = DEMO;
