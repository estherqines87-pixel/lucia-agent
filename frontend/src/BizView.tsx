// 业务全景——2.0 外壳一页。同一个客户 / 订单 / 项目在 Lucia、进销存财务、CRM、电商、聊天、单据里的记录认成同一个：找一个
// → 看「当前状态」（每个字段采用了哪个来源、为什么没采用另一个）+ 按凭证算的业务进度 + 各来源的时间线；待确认的对齐（老
// 板 / 经理一键合并或拆开）；企业规矩（看：老板 + 经理·加 / 停用：只老板·再验身）；集团主体与汇率（同上）。员工只看得到
// 自己负责的客户；自己负责客户的订单额 / 应收等金额只看不改（D2-1·企业开关），价格、成本等照旧是「经营数据」占位（后端
// 已按角色与负责人过滤，这里只照实显示）。CRM 负责人对到本系统账号在本页「CRM 负责人对应」卡。给任意一位客户指定负责人：
// 客户详情里的「负责人」一行（OwnerRow）——老板 / 经理能指定、换人、取消指定，员工只看。读接口失败三态：404 = 需要升级服
// 务端 / 其它 = LoadFail（后端说明 + 重试）/ 读到才显示——读不到绝不显示成「没有数据」。
import { useCallback, useEffect, useRef, useState, type ComponentType } from "react";
import BizDataTools from "./BizDataTools";   // 数据体检 / 跨系统报表 / 字段映射
import { bvApi } from "./bizviewApi";
import { uiConfirm } from "./confirm";
import { colon, getLang, t, td, tDemo, tf, useLang } from "./i18n";
import { LoadFail, loadErrMsg } from "./panelState";
import SegSlide from "./SegSlide";
import { QsBtn, QsCard, QsLink, QsPill, QsRow, QsSkelRow } from "./SysUI";

type Notify = (m: string) => void;
// C2「信息不一致」卡（frontend/src/BizConflicts.tsx 在 C2 分支）：用 import.meta.glob 条件挂载——文件不在 = 什么都不挂（构建照过），
// 合并进来后自动出现在本页（参数照 C2 约定：demo / notify）。C2 合并时请把 BizConflicts.tsx 加进 test_i18n_coverage_1013 的 NEW_PANELS。
const _bizConflicts = import.meta.glob("./BizConflicts.tsx", { eager: true }) as Record<string, { default?: ComponentType<{ demo?: boolean; notify?: Notify }> }>;
const BizConflicts: ComponentType<{ demo?: boolean; notify?: Notify }> | null = Object.values(_bizConflicts)[0]?.default || null;
// 编号一栏：后端把编号与来源分开给（code / source_label）→ 来源过词典、冒号与括号跟界面语言；老后端只有整串 value → 照
// 原样（整串过一次词典：「（已记录·只存指纹）」这类固定说明能译）。
function keyText(k: any): string {
  const zh = getLang() === "zh";
  const v = k?.code && k?.source_label ? (zh ? `${k.code}（${k.source_label}）` : `${k.code} (${td(String(k.source_label))})`) : td(String(k?.value ?? ""));
  return `${td(String(k?.label ?? ""))}${colon()}${v}`;
}
const KINDS: Array<[string, string]> = [["", "全部"], ["customer", "客户"], ["order", "订单"], ["project", "项目"], ["contract", "合同"]];
const STEP_TONE: Record<string, "ok" | "acc" | "bad" | "off"> = { done: "ok", claimed: "acc", disputed: "bad", todo: "off" };
const STEP_CN: Record<string, string> = { done: "有凭证", claimed: "缺凭证", disputed: "有争议", todo: "未到" };
const RULE_TARGETS: Array<[string, string]> = [["status", "状态"], ["money", "金额"], ["qty", "数量 / 库存"], ["terms", "合同条款"], ["identity", "基本信息"]];
const RULE_SOURCES: Array<[string, string]> = [["doc", "单据 / 签字凭证"], ["lucia", "Lucia 系统里的记录"], ["erp:*", "进销存 / 财务软件"],
  ["crm:*", "客户关系系统（CRM）"], ["ecom:*", "电商平台"], ["human", "员工确认"]];
const EV_STEPS: Array<[string, string]> = [["accepted", "验收"], ["delivered", "交付"], ["invoiced", "开票"], ["paid", "回款"], ["signed", "签约"]];
const DOC_KINDS: Record<string, Array<[string, string]>> = {
  accepted: [["acceptance_form", "签字验收单"], ["customer_confirmation", "客户书面确认"]],
  delivered: [["delivery_note", "送货单"], ["express", "快递单"]],
  invoiced: [["invoice", "发票"]], paid: [["bank_slip", "银行回单 / 流水"], ["statement", "对账单"]], signed: [["contract", "签字合同"]],
};

const DEMO_META = { enabled: true, is_boss: true, can_see_money: true, can_manage: true, legal_entities: [] as any[] };
const DEMO_LIST = [
  { id: 1, kind: "customer", kind_label: "客户", name: "Brightwave Trading Ltd.", aliases: ["Brightwave Trading"], keys: [{ label: "客户编码", value: "C0123（进销存 / 财务（金蝶））" }] },
  { id: 8, kind: "project", kind_label: "项目", name: "官网改版", aliases: [], keys: [{ label: "项目编号", value: "P-1（进销存 / 财务（金蝶））" }] },
];
const DEMO_ENTITY = {
  can_see_money: true,
  state: {
    entity: DEMO_LIST[1], legal_entities: [],
    fields: {
      status: { field_label: "状态", value: "完成", source_label: "进销存 / 财务（金蝶）", why: "采用进销存 / 财务（金蝶）的记录：「状态」以单据 / 签字凭证 > Lucia 系统里的记录 > 进销存 / 财务软件为准（平台默认）",
        others: [], signals: [{ source_label: "聊天（企业微信客户）", value: "还没验收", why_not: "客户聊天只当信号，不能作为「状态」的依据" }] },
    },
    flow: { label: "签约 → 交付 → 验收 → 开票 → 回款", why: "凭证已到「交付」这一步", steps: [
      { key: "signed", label: "签约", state: "done", why: "「签约」有凭证：Lucia" },
      { key: "delivered", label: "交付", state: "done", why: "「交付」有凭证：进销存 / 财务（金蝶）" },
      { key: "accepted", label: "验收", state: "claimed", why: "进销存 / 财务（金蝶）记为「验收」，但没有签字验收单、客户书面确认，不算走到这一步；另有 1 条聊天 / 外部说法只当信号" },
      { key: "invoiced", label: "开票", state: "todo", why: "「开票」还没有凭证" }, { key: "paid", label: "回款", state: "todo", why: "「回款」还没有凭证" }] },
  },
  timeline: [
    { id: 3, source_label: "聊天（企业微信客户）", field_label: "状态", value: "还没验收", tainted: true, class: "status", as_of: 1794300000, about: null },
    { id: 2, source_label: "进销存 / 财务（金蝶）", field_label: "状态", value: "完成", tainted: false, class: "status", as_of: 1794000000, about: null },
  ],
};

// 待确认的负责人·按负责人分组确认：一组一次最多确认这么多位（再多的分批）；组里超过这么多行先收起
const HELD_GROUP_MAX = 200;
const HELD_GROUP_FOLD = 5;

// 成员怎么显示：姓名（部门） · 登录邮箱——重名的靠部门与邮箱分开（登录账号是手机号的后端不给）
const memberText = (m: any) => [String(m?.name || m?.user_id || ""), m?.dept ? `（${td(String(m.dept))}）` : "", m?.account ? ` · ${String(m.account)}` : ""].join("");
// 指定 / 换人 / 取消指定没办成时怎么说：再验身没过或过期、没有权限、其余照后端给的原因
const ownerFailText = (x: any) => x?.status === 428 ? t("身份验证没有通过或已过期")
  : x?.status === 403 ? t("只有老板和经理能指定负责人") : td(String(x?.detail || t("没办成，请稍后再试")));

const fmtDate = (v: any) => {
  const n = Number(v);
  if (!n) return "";
  const d = new Date(n * 1000);
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
};
const showVal = (f: any) => {
  const v = f?.value;
  if (v === null || v === undefined || v === "") return "—";
  if (typeof v === "number" && v > 1e8 && (f?.class === "status" || /_at$|date/.test(String(f?.field || "")))) return fmtDate(v);
  const s = typeof v === "object" ? JSON.stringify(v) : String(v);
  return f?.currency && !f?.masked ? `${s} ${f.currency}` : s;
};

export default function BizView({ demo, notify, narrow }: { demo?: boolean; notify?: Notify; narrow?: boolean }) {
  useLang();
  const ping = (m: string) => notify?.(m);
  const [meta, setMeta] = useState<any>(demo ? DEMO_META : null);
  const [outdated, setOutdated] = useState(false);
  const [fail, setFail] = useState<string | null>(null);
  const [qs, setQs] = useState("");
  const [kind, setKind] = useState("");
  const [le, setLe] = useState("");
  const [list, setList] = useState<any[] | null>(demo ? DEMO_LIST : null);
  const [listFail, setListFail] = useState<string | null>(null);
  const [sel, setSel] = useState<number | null>(demo ? 8 : null);
  const [ent, setEnt] = useState<any>(demo ? DEMO_ENTITY : null);
  const [entFail, setEntFail] = useState<string | null>(null);
  // 给客户指定负责人要挑的成员名单：与「CRM 负责人对应」卡的下拉同一个来源（GET …/owner-map 回包里的 members·老板 + 经理）。
  // 那张卡读到了就顺手用它的；它没读到 / 还没读完，客户详情里要用时自己读一次。读不到分三态，绝不当成「没有成员」。
  const [team, setTeam] = useState<any[] | null>(demo ? [] : null);
  const [teamFail, setTeamFail] = useState<string | null>(null);
  const teamBusy = useRef(false);
  const [ownerRev, setOwnerRev] = useState(0);            // 在客户详情里改了负责人 → 「CRM 负责人对应」卡重读一次（待确认的那几行会变）
  const selRef = useRef<number | null>(null);
  selRef.current = sel;
  const entSeq = useRef(0);                               // 只认最后一次发出的读详情请求（先发的后到不覆盖）

  const loadMeta = useCallback(async () => {
    if (demo) return;
    try { setMeta(await bvApi.meta()); setFail(null); }
    catch (e: any) { if (e?.status === 404) setOutdated(true); else setFail(loadErrMsg(e)); }
  }, [demo]);
  useEffect(() => { void loadMeta(); }, [loadMeta]);

  const search = useCallback(async () => {
    if (demo) return;
    setList(null); setListFail(null);
    try { setList((await bvApi.search(qs.trim(), kind, le)).items || []); }
    catch (e: any) { setListFail(loadErrMsg(e)); }
  }, [demo, qs, kind, le]);
  useEffect(() => { if (meta?.enabled && !demo) void search(); }, [meta?.enabled, kind, le]);   // eslint-disable-line react-hooks/exhaustive-deps

  // soft = 不先清成骨架、原地换成新读到的（在别的卡里改了这位客户的负责人时用——页面不跳）；读不到照样落到 LoadFail，不留旧的
  const openEnt = useCallback(async (id: number, soft = false) => {
    setSel(id);
    if (demo) return;
    const my = ++entSeq.current;
    if (!soft) { setEnt(null); setEntFail(null); }
    try { const r = await bvApi.entity(id, le); if (my === entSeq.current) { setEnt(r); setEntFail(null); } }
    catch (e: any) { if (my === entSeq.current) { setEnt(null); setEntFail(e?.status === 404 ? t("找不到这条记录，或你没有权限查看") : loadErrMsg(e)); } }
  }, [demo, le]);
  const loadTeam = useCallback(async () => {
    if (demo || teamBusy.current) return;
    teamBusy.current = true;
    try { setTeam((await bvApi.ownerMap()).members || []); setTeamFail(null); }
    catch (e: any) { setTeamFail(e?.status === 404 ? t("需要升级服务端后才能指定负责人") : loadErrMsg(e)); }
    finally { teamBusy.current = false; }
  }, [demo]);
  const onOwnerData = useCallback((d: any) => { if (Array.isArray(d?.members)) { setTeam(d.members); setTeamFail(null); } }, []);
  // 客户详情里改了负责人：详情整块重读（三态）+ 「CRM 负责人对应」卡重读
  const ownerSetHere = useCallback(() => { setOwnerRev((n) => n + 1); const id = selRef.current; if (id != null) void openEnt(id); }, [openEnt]);
  // 「CRM 负责人对应」卡里确认了负责人：正开着的客户详情原地重读（可能就是这一位）
  const ownerSetThere = useCallback(() => { const id = selRef.current; if (id != null) void openEnt(id, true); }, [openEnt]);

  if (outdated) return <div className={`qs qs-page${narrow ? " qs-one" : ""}`}><QsCard><div className="qs-note">{t("需要升级服务端后才能使用业务全景")}</div></QsCard></div>;
  if (fail !== null) return <div className={`qs qs-page${narrow ? " qs-one" : ""}`}><QsCard><LoadFail msg={fail} onRetry={() => { setFail(null); void loadMeta(); }} /></QsCard></div>;
  if (!meta) return <div className={`qs qs-page${narrow ? " qs-one" : ""}`}><QsCard>{[0, 1, 2].map((i) => <QsSkelRow key={i} i={i} />)}</QsCard></div>;
  if (!meta.enabled) return <div className={`qs qs-page${narrow ? " qs-one" : ""}`}><QsCard><div className="qs-note">{t("业务全景已关闭（老板可在「员工与权限」里打开）")}</div></QsCard></div>;
  const les: any[] = meta.legal_entities || [];

  return (
    <div className={`qs qs-page${narrow ? " qs-one" : ""}`}>
      <section className="qs-hero qs-in" aria-label={t("业务全景")}>
        <div className="qs-hero-main">
          <div style={{ minWidth: 0 }}>
            <div className="qs-hero-tt">{t("业务全景")}</div>
            <div className="qs-hero-sub">{t("同一个客户、订单、项目在各系统和渠道里的记录认成同一个；当前值按「底线 > 公司规矩」算，每一项都说清楚依据。")}</div>
          </div>
        </div>
        {les.length > 0 && (
          <div className="qs-hero-side">
            <select className="qs-input" aria-label={t("按主体看")} value={le} onChange={(e) => setLe(e.target.value)}>
              <option value="">{t("合并视图（全部主体）")}</option>
              {les.map((x) => <option key={x.key} value={x.key}>{td(String(x.name || x.key))}</option>)}
            </select>
          </div>
        )}
      </section>

      <QsCard title={t("找客户 / 订单 / 项目")} sub={meta.can_see_money ? "" : meta.money_scope === "own"
        ? t("只显示你负责的客户；你负责客户的订单额、应收等金额可以看（只能看，不能改）")
        : t("只显示你负责的客户；金额与价格只有老板和经理能看")}>
        <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center", padding: "2px 0 8px" }}>
          <input className="qs-input" style={{ flex: "1 1 220px" }} value={qs} placeholder={t("名称、编号、手机号或邮箱")}
            onChange={(e) => setQs(e.target.value)} onKeyDown={(e) => { if (e.key === "Enter") void search(); }} />
          <QsBtn kind="pri" sm onClick={() => void search()}>{t("查找")}</QsBtn>
          <SegSlide size="sm" value={kind} options={KINDS.map(([k, l]) => [k, t(l)] as [string, string])} onChange={setKind} label={t("类别")} />
        </div>
        {listFail !== null ? <LoadFail msg={listFail} onRetry={() => void search()} />
          : list == null ? [0, 1].map((i) => <QsSkelRow key={i} i={i} />)
            : !list.length ? <div className="qs-note" style={{ padding: "10px 0" }}>{qs.trim() ? t("没有对得上的记录") : t("还没有业务数据：接入订单、客户、电商、单据后会自动出现在这里")}</div>
              : (demo ? tDemo(list) : list).map((x, i) => (   // E5-3：演示数据跟界面语言（真实数据原样）
                <QsRow key={x.id} i={i} first={i === 0} go onClick={() => void openEnt(x.id)}
                  title={td(String(x.name || ""))} tag={<span style={{ marginLeft: 8 }}><QsPill tone={sel === x.id ? "acc" : "off"}>{td(String(x.kind_label || ""))}</QsPill></span>}
                  desc={[...(x.aliases || []).slice(0, 2).map((a: string) => `${t("也叫")} ${a}`),
                    ...(x.keys || []).slice(0, 3).map((k: any) => keyText(k))].join(" · ")} />
              ))}
      </QsCard>

      {sel != null && (
        <EntityCard ent={demo ? tDemo(ent) : ent} fail={entFail} canManage={!!meta.can_manage} demo={demo} ping={ping}
          team={team} teamFail={teamFail} onLoadTeam={() => void loadTeam()} onOwnerSet={ownerSetHere}
          onRetry={() => void openEnt(sel)} onClose={() => { entSeq.current += 1; setSel(null); setEnt(null); }} />
      )}
      {BizConflicts && <BizConflicts demo={demo} notify={notify} />}
      {meta.can_manage && <BizDataTools demo={demo} isBoss={!!meta.is_boss} notify={ping} onOpenEntity={(id) => void openEnt(id)} />}
      {meta.can_manage && <PendingCard demo={demo} ping={ping} onChanged={() => void search()} />}
      {meta.can_manage && <OwnerMapCard demo={demo} ping={ping} rev={ownerRev} onData={onOwnerData} onOwnerSet={ownerSetThere} />}
      {meta.can_manage && <RulesCard demo={demo} ping={ping} isBoss={!!meta.is_boss} />}
      {meta.can_manage && <SettingsCard demo={demo} ping={ping} isBoss={!!meta.is_boss} onSaved={() => void loadMeta()} />}
    </div>
  );
}

function EntityCard({ ent, fail, canManage, demo, ping, team, teamFail, onLoadTeam, onOwnerSet, onRetry, onClose }: {
  ent: any; fail: string | null; canManage: boolean; demo?: boolean; ping: Notify;
  team: any[] | null; teamFail: string | null; onLoadTeam: () => void; onOwnerSet: () => void; onRetry: () => void; onClose: () => void;
}) {
  const [open, setOpen] = useState<string | null>(null);
  const [evStep, setEvStep] = useState("accepted");
  const [evKind, setEvKind] = useState("acceptance_form");
  const [evDate, setEvDate] = useState("");
  const [busy, setBusy] = useState(false);
  if (fail !== null) return <QsCard title={t("详情")} action={<QsLink onClick={onClose}>{t("收起")}</QsLink>}><LoadFail msg={fail} onRetry={onRetry} /></QsCard>;
  if (!ent) return <QsCard title={t("详情")}>{[0, 1, 2].map((i) => <QsSkelRow key={i} i={i} />)}</QsCard>;
  const st = ent.state || {};
  const e = st.entity || {};
  const fields: any[] = Object.values(st.fields || {});
  const flow = st.flow;
  const reg = async () => {
    if (demo || busy) return;
    if (!(await uiConfirm(t("登记这条凭证？登记人会记在业务全景里，之后这一步按这条凭证算。")))) return;
    setBusy(true);
    try { await bvApi.evidence(Number(e.id), { step: evStep, doc_kind: evKind, date: evDate }); ping(t("已登记")); onRetry(); }
    catch (x: any) { ping(td(String(x?.detail || t("没登记上，请稍后再试")))); }
    finally { setBusy(false); }
  };
  return (
    <>
      <QsCard title={td(String(e.name || ""))} sub={[td(String(e.kind_label || "")), ...(e.aliases || []).map((a: string) => `${t("也叫")} ${a}`)].join(" · ")}
        action={<QsLink onClick={onClose}>{t("收起")}</QsLink>}>
        {(e.keys || []).length > 0 && <div className="qs-note" style={{ paddingBottom: 6 }}>{(e.keys || []).map((k: any) => keyText(k)).join(" · ")}</div>}
        {ent.money_scope === "own" ? <div className="qs-note">{t("这是你负责的客户：订单额、应收、回款这些金额你可以看（只能看，不能改）；单价、成本等仍只有老板和经理能看。")}</div>
          : !ent.can_see_money && <div className="qs-note">{t("金额与价格属于经营数据，只有老板和经理能看。")}</div>}
        {e.kind === "customer" && "owner_uid" in e && (
          <OwnerRow key={e.id} e={e} own={ent.money_scope === "own"} canManage={canManage} demo={demo} ping={ping}
            team={team} teamFail={teamFail} onLoadTeam={onLoadTeam} onChanged={onOwnerSet} />
        )}
        {flow && (
          <div style={{ padding: "6px 0 10px" }}>
            <div style={{ fontSize: 13, color: "var(--qs-ink2)", marginBottom: 6 }}>{td(String(flow.label || ""))} · {td(String(flow.why || ""))}</div>
            {(flow.steps || []).map((s: any, i: number) => (
              <QsRow key={s.key} i={i} first={i === 0} title={td(String(s.label || ""))} desc={td(String(s.why || ""))}
                right={<QsPill tone={STEP_TONE[s.state] || "off"}>{t(STEP_CN[s.state] || "未到")}</QsPill>} />
            ))}
          </div>
        )}
      </QsCard>
      <QsCard title={t("当前值与依据")} sub={t("每一项采用了哪个来源、为什么没采用别的")}>
        {!fields.length ? <div className="qs-note" style={{ padding: "10px 0" }}>{t("这条记录还没有字段")}</div>
          : fields.map((f: any, i: number) => {
            const k = String(f.field || i);
            const sub = f.by_legal_entity ? Object.entries(f.by_legal_entity) as Array<[string, any]> : null;
            return (
              <QsRow key={k} i={i} first={i === 0} onClick={() => setOpen(open === k ? null : k)}
                title={td(String(f.field_label || f.field || ""))}
                desc={sub ? sub.map(([le, r]) => `${le || t("默认主体")}${colon()}${showVal(r)}`).join("；") : `${showVal(f)} · ${td(String(f.source_label || "—"))}`}
                right={(f.signals || []).length ? <QsPill tone="acc">{t("有聊天说法")}</QsPill> : (f.others || []).some((o: any) => o.differs) ? <QsPill tone="bad">{t("说法不同")}</QsPill> : null}>
                {open === k && (
                  <div style={{ padding: "6px 0 2px", fontSize: 13, color: "var(--qs-ink2)", display: "grid", gap: 4 }}>
                    <div>{td(String(f.why || ""))}</div>
                    {f.consolidated && <div>{t("合并")}{colon()}{Object.entries(f.consolidated.by_currency || {}).map(([c, v]) => `${v} ${c}`).join(" + ")}
                      {f.consolidated.converted ? ` ≈ ${f.consolidated.converted} ${f.consolidated.base_currency}` : ""} · {td(String(f.consolidated.note || ""))}</div>}
                    {(f.others || []).map((o: any) => <div key={o.assertion_id}>· {td(String(o.source_label))}{colon()}{showVal(o)} — {td(String(o.why_not || ""))}</div>)}
                    {(f.signals || []).map((o: any) => <div key={o.assertion_id}>· {td(String(o.source_label))}{colon()}{showVal(o)} — {td(String(o.why_not || ""))}</div>)}
                  </div>
                )}
              </QsRow>
            );
          })}
      </QsCard>
      {canManage && flow && (
        <QsCard title={t("登记凭证")} sub={t("拿到签字验收单、客户书面确认、发票或银行回单后在这里登记，这一步就按凭证算")}>
          <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center", padding: "2px 0 6px" }}>
            <select className="qs-input" aria-label={t("哪一步")} value={evStep} onChange={(x) => { setEvStep(x.target.value); setEvKind((DOC_KINDS[x.target.value] || [["", ""]])[0][0]); }}>
              {EV_STEPS.map(([k, l]) => <option key={k} value={k}>{t(l)}</option>)}
            </select>
            <select className="qs-input" aria-label={t("凭证种类")} value={evKind} onChange={(x) => setEvKind(x.target.value)}>
              {(DOC_KINDS[evStep] || []).map(([k, l]) => <option key={k} value={k}>{t(l)}</option>)}
            </select>
            <input className="qs-input" type="date" aria-label={t("日期")} value={evDate} onChange={(x) => setEvDate(x.target.value)} />
            <QsBtn sm kind="pri" disabled={busy} onClick={() => void reg()}>{t("登记")}</QsBtn>
          </div>
        </QsCard>
      )}
      <QsCard title={t("时间线")} sub={t("各来源谁在什么时候说了什么（聊天和外部说法只当信号）")}>
        {!(ent.timeline || []).length ? <div className="qs-note" style={{ padding: "10px 0" }}>{t("还没有动静")}</div>
          : (ent.timeline || []).slice(0, 120).map((x: any, i: number) => (
            <QsRow key={x.id} i={i} first={i === 0}
              title={`${td(String(x.field_label || ""))}${colon()}${showVal(x)}`}
              tag={x.tainted ? <span style={{ marginLeft: 8 }}><QsPill tone="acc">{t("只当信号")}</QsPill></span> : undefined}
              desc={[fmtDate(x.as_of || x.recorded_at), td(String(x.source_label || "")),
                x.about ? `${td(String(x.about.kind_label || ""))} ${td(String(x.about.name || ""))}` : ""].filter(Boolean).join(" · ")} />
          ))}
      </QsCard>
    </>
  );
}

// 客户详情里的「负责人」一行：补上「给任意一位客户指定负责人」的入口（后端接口早就有，原来界面上只有「待确认的负责人」
// 在调）。后端回包里关于负责人只有两样：state.entity.owner_uid（老板 / 经理**指定**的账号·没指定是空）与 money_scope（
// 员工看时 "own" = 你是负责人）。所以这里能说清的是：有没有人指定、指定的是谁（老板 / 经理凭成员名单认出姓名；员工只知
// 道是不是自己）。没指定时「自动认」到的是谁回包里没有——照实说显示不出，不编。谁能操作只看后端给的 can_manage（老板 +
// 经理）；员工只看、没有按钮。指定 / 换人 / 取消都先过应用内确认，再调带再验身的那个指定负责人封装（取消 = 账号传 0：后
// 端把 0 / 空都当「取消指定」）。
function OwnerRow({ e, own, canManage, demo, ping, team, teamFail, onLoadTeam, onChanged }: {
  e: any; own: boolean; canManage: boolean; demo?: boolean; ping: Notify;
  team: any[] | null; teamFail: string | null; onLoadTeam: () => void; onChanged: () => void;
}) {
  const [picking, setPicking] = useState(false);
  const [pick, setPick] = useState("");
  const [busy, setBusy] = useState(false);
  const cur: number | null = e.owner_uid == null ? null : Number(e.owner_uid);
  // 成员名单只在用得着的时候读：要显示「指定的是谁」，或正在挑人（「CRM 负责人对应」卡已经读到的话直接用它的）
  const needTeam = canManage && !demo && team == null && teamFail == null && (cur != null || picking);
  useEffect(() => { if (needTeam) onLoadTeam(); }, [needTeam]);   // eslint-disable-line react-hooks/exhaustive-deps
  const members: any[] = team || [];
  const curM = cur == null ? null : members.find((m) => Number(m.user_id) === cur) || null;
  const cust = td(String(e.name || `#${e.id}`));
  const save = async () => {
    if (demo) { ping(t("演示模式不会真的修改")); return; }
    const uid = Number(pick);
    const m = members.find((x) => Number(x.user_id) === uid);
    if (!canManage || busy || !uid || !m || uid === cur) return;
    const ask = cur == null
      ? tf("指定「{x}」为「{y}」的负责人？指定后 TA 能看到这位客户的订单额、应收等金额；原来自动认的负责人不再算数。", { x: memberText(m), y: cust })
      : tf("把「{y}」的负责人换成「{x}」？换了之后 TA 能看到这位客户的订单额、应收等金额；原来指定的那位、原来自动认的负责人都不再算数。", { x: memberText(m), y: cust });
    if (!(await uiConfirm(ask))) return;
    setBusy(true);
    try { await bvApi.setOwner(Number(e.id), uid); ping(t("已指定，TA 现在是这位客户的负责人")); setPicking(false); onChanged(); }
    catch (x: any) { ping(ownerFailText(x)); }
    finally { setBusy(false); }
  };
  const clear = async () => {
    if (demo) { ping(t("演示模式不会真的修改")); return; }
    if (!canManage || busy || cur == null) return;
    if (!(await uiConfirm(tf("取消给「{y}」指定的负责人？取消后回到自动认的口径：订单上的销售、CRM 里对上的负责人、被分配询盘的同事才算负责人；现在指定的这位如果不在其中，就看不到这位客户的金额了。", { y: cust })))) return;
    setBusy(true);
    try { await bvApi.setOwner(Number(e.id), 0); ping(t("已取消指定，回到自动认的口径")); setPicking(false); onChanged(); }
    catch (x: any) { ping(ownerFailText(x)); }
    finally { setBusy(false); }
  };
  // 现在的负责人是谁、怎么来的——回包里能区分到哪一步就说到哪一步
  const who = !canManage
    ? (cur != null ? (own ? t("你是这位客户的负责人（老板 / 经理指定的）") : t("老板 / 经理已经给这位客户指定了负责人"))
      : own ? t("你是这位客户的负责人（自动认的：订单上的销售、CRM 里对上的负责人或被分配询盘的同事是你）") : t("还没有人指定负责人（按自动认的算）"))
    : cur == null ? t("还没有人指定负责人。现在按自动认的算：订单上的销售、CRM 里对上的负责人、被分配询盘的同事——这里显示不出自动认到的是谁。")
      : curM ? memberText(curM)
        : team == null ? (teamFail !== null ? t("已经指定了负责人，但成员名单没读到，暂时显示不出是谁") : t("正在读取成员名单…"))
          : t("指定的负责人不在可选成员名单里（可能是老板本人，或这个账号已停用）");
  return (
    <QsRow first title={t("负责人")}
      tag={<span style={{ marginLeft: 8 }}><QsPill tone={cur != null ? "ok" : own ? "acc" : "off"}>
        {cur != null ? t("老板 / 经理指定的") : own ? t("自动认的") : t("还没有指定")}</QsPill></span>}
      desc={who}
      right={canManage && !picking ? (
        <span style={{ display: "flex", gap: 6, flexWrap: "wrap", justifyContent: "flex-end" }}>
          <QsBtn sm kind={cur == null ? "pri" : undefined} disabled={busy} onClick={() => { setPick(""); setPicking(true); }}>{cur == null ? t("指定负责人") : t("换一位")}</QsBtn>
          {cur != null && <QsBtn sm disabled={busy} onClick={() => void clear()}>{t("取消指定")}</QsBtn>}
        </span>
      ) : undefined}>
      {canManage && team == null && teamFail !== null && (picking || cur != null) && <LoadFail msg={teamFail} onRetry={onLoadTeam} />}
      {canManage && picking && !(team == null && teamFail !== null) && (
        team == null ? <QsSkelRow i={0} />
          : !members.length ? <div className="qs-note" style={{ padding: "4px 0 0" }}>{t("没有可选的成员：除老板外，本公司还没有在用的账号")}</div>
            : (
              <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center", padding: "6px 0 2px" }}>
                <select className="qs-input" style={{ flex: "1 1 220px", minWidth: 0 }} aria-label={t("选一位成员")} disabled={busy} value={pick} onChange={(x) => setPick(x.target.value)}>
                  <option value="">{t("请选一位成员")}</option>
                  {members.map((m) => <option key={m.user_id} value={m.user_id} disabled={Number(m.user_id) === cur}>
                    {memberText(m)}{Number(m.user_id) === cur ? ` · ${t("现在的负责人")}` : ""}</option>)}
                </select>
                <QsBtn sm kind="pri" disabled={busy || !pick || Number(pick) === cur} onClick={() => void save()}>{t("确定")}</QsBtn>
                <QsBtn sm disabled={busy} onClick={() => setPicking(false)}>{t("先不改")}</QsBtn>
              </div>
            )
      )}
    </QsRow>
  );
}

function PendingCard({ demo, ping, onChanged }: { demo?: boolean; ping: Notify; onChanged: () => void }) {
  const [items, setItems] = useState<any[] | null>(demo ? [] : null);
  const [fail, setFail] = useState<string | null>(null);
  const load = useCallback(async () => {
    if (demo) return;
    try { setItems((await bvApi.pending()).items || []); setFail(null); } catch (e: any) { setFail(loadErrMsg(e)); }
  }, [demo]);
  useEffect(() => { void load(); }, [load]);
  const act = async (id: number, action: "merge" | "split") => {
    if (action === "merge" && !(await uiConfirm(t("确认这两条是同一个？合并后两边的编号和名字都认到同一个上（以后可以撤销）。")))) return;
    try { await bvApi.decide(id, action); ping(action === "merge" ? t("已合并") : t("已拆开，以后不再提这一对")); void load(); onChanged(); }
    catch (e: any) { ping(td(String(e?.detail || t("没办成，请稍后再试")))); }
  };
  return (
    <QsCard title={t("待确认的对齐")} sub={t("名字相近、编号对不上的，系统不替你合并——你确认是不是同一个")}>
      {fail !== null ? <LoadFail msg={fail} onRetry={() => void load()} />
        : items == null ? [0, 1].map((i) => <QsSkelRow key={i} i={i} />)
          : !items.length ? <div className="qs-note" style={{ padding: "10px 0" }}>{t("没有待确认的")}</div>
            : items.map((p, i) => (
              <QsRow key={p.id} i={i} first={i === 0}
                title={`${td(String(p.a?.name || ""))} ⇄ ${td(String(p.b?.name || ""))}`}
                desc={`${td(String(p.kind_label || ""))} · ${td(String(p.reasons || ""))}`}
                right={<span style={{ display: "flex", gap: 6 }}>
                  <QsBtn sm kind="pri" onClick={() => void act(p.id, "merge")}>{t("是同一个")}</QsBtn>
                  <QsBtn sm onClick={() => void act(p.id, "split")}>{t("不是")}</QsBtn></span>} />
            ))}
    </QsCard>
  );
}

// CRM 负责人对应：CRM 同步来的负责人自动成为该客户的负责人候选（你在业务全景里指定的优先）。按姓名 / 邮箱对得上本公司成
// 员的自动认；只给编号、重名、对不上的列在这里由老板或经理手动对到人——只在本系统里记，不查任何通讯录。
function OwnerMapCard({ demo, ping, rev, onData, onOwnerSet }: {
  demo?: boolean; ping: Notify; rev?: number; onData?: (d: any) => void; onOwnerSet?: () => void;
}) {
  const [data, setData] = useState<any>(demo ? { items: [], members: [], unmatched: 0 } : null);
  const onDataRef = useRef(onData);          // R9：读到的成员名单顺手交给客户详情里的「负责人」一行用（同一个来源，不另读一遍）
  onDataRef.current = onData;
  const [fail, setFail] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [openG, setOpenG] = useState<Record<number, boolean>>({});                                   // 哪几组展开看全部客户
  const [prog, setProg] = useState<{ uid: number; done: number; total: number } | null>(null);       // 分组确认的进度
  const [runNote, setRunNote] = useState("");                                                        // 上一次分组确认中途停下的说明
  const load = useCallback(async () => {
    if (demo) return;
    try { const d = await bvApi.ownerMap(); setData(d); setFail(null); onDataRef.current?.(d); } catch (e: any) { setFail(loadErrMsg(e)); }
  }, [demo]);
  useEffect(() => { void load(); }, [load, rev]);      // rev：客户详情里改了某位客户的负责人 → 重读（待确认的那几行会变）
  const bind = async (it: any, v: string) => {
    if (demo) { ping(t("演示模式不会真的修改")); return; }
    setBusy(true);
    try { await bvApi.bindOwner(String(it.source), String(it.owner), v ? Number(v) : null); ping(v ? t("已对上") : t("已取消对应")); await load(); }
    catch (e: any) { ping(e?.status === 428 ? t("身份验证没有通过或已过期") : td(String(e?.detail || t("没办成，请稍后再试")))); }
    finally { setBusy(false); }
  };
  // 待确认的负责人：CRM 里写的负责人有两种情况先不算数（客户是按公司名称或联系方式对上的 / CRM 里两条记录写的不一样），等
  // 老板或经理逐位确认。确认 = 指定这位客户的负责人（现成的接口）——一次只确认一位，不做批量按钮（一下放开一批人的金额可见
  // 范围，容易点错）。
  const confirmOwner = async (h: any) => {
    if (demo) { ping(t("演示模式不会真的修改")); return; }
    if (!h?.uid || busy) return;
    const who = String(h.uid_name || members.find((m) => Number(m.user_id) === Number(h.uid))?.name || h.owner || "");
    const cust = td(String(h.customer || `#${h.entity_id}`));
    if (!(await uiConfirm(tf("确认由「{x}」负责「{y}」？确认后 TA 能看到这位客户的订单额、应收等金额。", { x: who, y: cust })))) return;
    setBusy(true); setRunNote("");
    try { await bvApi.setOwner(Number(h.entity_id), Number(h.uid)); ping(t("已确认，TA 现在是这位客户的负责人")); await load(); onOwnerSet?.(); }
    catch (e: any) { ping(e?.status === 428 ? t("身份验证没有通过或已过期") : td(String(e?.detail || t("没办成，请稍后再试")))); }
    finally { setBusy(false); }
  };
  const items: any[] = data?.items || [];
  const members: any[] = data?.members || [];
  const held: any[] = data?.held_items || [];
  const heldMore = Math.max(0, Number(data?.held || 0) - held.length);
  const whoOf = (h: any) => String(h.uid_name || members.find((m) => Number(m.user_id) === Number(h.uid))?.name || "");
  // 编号对编号：每行是 CRM 里的一位用户。认定只看记下来的「CRM 用户编号 ↔ 账号编号」这一对——第一次按登录邮箱 / 姓名 / 部
  // 门自动对上，分不出的在这里选一次；之后 CRM 里改名字、换邮箱都不影响。老写法（没有编号的老数据）照旧按姓名 / 邮箱现比。
  const hkey = (h: any) => String(h.owner_key || h.owner || "");                 // 待确认行里「是 CRM 的哪一位」：有编号用编号（两位重名的靠它分开）
  const crmName = (it: any) => String(it.owner_name || it.owner_email || it.owner_id || it.owner || "");
  const acctText = (m: any) => [String(m.name || m.user_id), m.dept ? `（${td(String(m.dept))}）` : "", m.account ? ` · ${String(m.account)}` : ""].join("");
  const howText = (it: any) => it.how === "emp" ? t("工号一致自动对上") : it.how === "email" ? t("邮箱一致自动对上") : it.how === "name" ? t("姓名一致自动对上") : it.how === "dept" ? t("姓名和部门一致自动对上")
    : it.how === "bound" ? (it.by_name ? tf("{x} 手动选的", { x: String(it.by_name) }) : t("手动对上")) : it.how === "matched" ? t("按姓名 / 邮箱对上")
      : it.how === "off" ? t("已取消对应") : t("还没对上");
  const pickList = (it: any) => {                                                // 下拉里的成员：名字相同的排前面并标出来
    const same = new Set<number>((it.same_name || []).map((x: any) => Number(x)));
    const first = members.filter((m) => same.has(Number(m.user_id)));
    return { same, list: [...first, ...members.filter((m) => !same.has(Number(m.user_id)))] };
  };
  // 按负责人分组（R4 续）：只收「按名称对上（name_only）+ 已对上账号」的行；这位客户在待确认表里还有别的说法（另一位候选人 / 没对上账号的 /
  // 有争议的）就不进组、只能逐条确认。有争议的、没对上账号的行不进任何分组按钮。没有全局的批量按钮——一次只放开一个人名下的客户。
  const heldSay = new Map<number, Set<string>>();
  for (const h of held) {
    const k = Number(h.entity_id);
    heldSay.set(k, (heldSay.get(k) || new Set<string>()).add(h.why === "name_only" && h.uid ? `u${Number(h.uid)}` : `x${h.source}|${hkey(h)}|${h.why}`));
  }
  const groupable = (h: any) => h.why === "name_only" && !!h.uid && heldSay.get(Number(h.entity_id))?.size === 1;
  const byUid = new Map<number, Map<number, any>>();          // 账号 → （客户编号 → 那一行）：同一位客户只算一次
  for (const h of held) {
    if (!groupable(h)) continue;
    const m = byUid.get(Number(h.uid)) || new Map<number, any>();
    if (!m.has(Number(h.entity_id))) m.set(Number(h.entity_id), h);
    byUid.set(Number(h.uid), m);
  }
  const groups = [...byUid.entries()].filter(([, m]) => m.size > 1).map(([uid, m]) => ({ uid, rows: [...m.values()], who: whoOf([...m.values()][0]) || String(uid) }));
  const grouped = new Set<any>(groups.flatMap((g) => g.rows));
  const loose = held.filter((h) => !grouped.has(h));
  // 分组确认 = 逐个调同一条「指定负责人」接口（不加新接口）：顺序调用、显示进度；中途有一位没成就停下，照实说确认了几位、哪一位没成、为什么
  // R5：这条接口要再验身。第一位经 withReauth（没验过身 → 弹一次框）；之后各位不经它——10 分钟窗口内不会再被拦，
  // 窗口刚好过了（或弹框被取消）就是一次 428：按「没确认成」停下并照实说，不在循环中间反复弹框。
  const confirmGroup = async (g: { uid: number; rows: any[]; who: string }) => {
    if (demo) { ping(t("演示模式不会真的修改")); return; }
    if (busy) return;
    const batch = g.rows.filter(groupable).slice(0, HELD_GROUP_MAX);
    const n = batch.length;
    if (!n) return;
    const more = g.rows.length > n ? tf("（这一组共 {m} 位，一次最多确认 {n} 位，剩下的确认完再继续。）", { m: g.rows.length, n }) : "";
    if (!(await uiConfirm(tf("确认这 {n} 位客户都由「{x}」负责？确认后 TA 能看到这 {n} 位客户的订单额、应收等金额。可以先取消，展开名单核对后再确认。", { n, x: g.who }) + more))) return;
    setBusy(true); setRunNote(""); setProg({ uid: g.uid, done: 0, total: n });
    let done = 0;
    let stop = "";
    for (const h of batch) {
      try {
        await (done === 0 ? bvApi.setOwner : bvApi.setOwnerNoAsk)(Number(h.entity_id), Number(g.uid));
        done += 1; setProg({ uid: g.uid, done, total: n });
      }
      catch (e: any) {
        stop = tf("已确认 {a} / {n} 位；「{y}」没确认成：{w}。其余的没有动，请处理后再继续。",
          { a: done, n, y: td(String(h.customer || `#${h.entity_id}`)),
            w: e?.status === 428 ? t("身份验证没有通过或已过期") : td(String(e?.detail || t("没办成，请稍后再试"))) });
        break;
      }
    }
    setProg(null);
    if (stop) { setRunNote(stop); ping(stop); } else ping(tf("已确认 {n} 位客户由「{x}」负责", { n: done, x: g.who }));
    try { await load(); } finally { setBusy(false); }
    if (done) onOwnerSet?.();
  };
  const heldRow = (h: any, i: number) => (
    <QsRow key={`${h.entity_id}|${h.source}|${hkey(h)}`} i={i} first={i === 0}
      title={<>{td(String(h.customer || `#${h.entity_id}`))} <span style={{ marginLeft: 6 }}><QsPill tone={h.why === "disputed" ? "bad" : "acc"}>
        {h.why === "disputed" ? t("两条记录不一致") : t("按名称对上")}</QsPill></span></>}
      desc={`${td(String(h.source_label || ""))} · ${t("CRM 里写的负责人")}${colon()}${String(h.owner || "")}${h.owner_email ? `（${String(h.owner_email)}）` : ""}${h.uid ? ` · ${t("对到的账号")}${colon()}${whoOf(h) || String(h.uid)}` : ` · ${t("还没对上账号")}`}`}
      why={h.why === "disputed" ? t("CRM 里有两条记录写的负责人不一样") : t("这位客户是按公司名称或联系方式对上的，请确认")}
      right={<QsBtn sm kind="pri" disabled={busy || !h.uid} onClick={() => void confirmOwner(h)}
        title={h.uid ? undefined : t("还没对上账号：请先在上面把这位负责人对到本公司的成员，再回来确认")}>{t("确认由 TA 负责")}</QsBtn>}>
      {!h.uid && <div className="qs-note" style={{ padding: "2px 0 0" }}>{t("还没对上账号：请先在上面把这位负责人对到本公司的成员，再回来确认")}</div>}
    </QsRow>
  );
  const heldBlock = held.length > 0 && (
    <div style={{ marginTop: items.length ? 12 : 0, paddingTop: items.length ? 10 : 0, borderTop: items.length ? "1px solid var(--qs-line)" : undefined }}>
      <div style={{ fontSize: 13, fontWeight: 600, color: "var(--qs-ink)" }}>{t("待确认的负责人")} · {held.length + heldMore}</div>
      <div className="qs-note" style={{ padding: "4px 0 6px" }}>{t("下面这些客户在 CRM 里写的负责人暂时没有算数，你确认后才生效；确认之前 TA 不会因此看到这位客户的金额。请核对后确认。")}</div>
      {runNote && <div className="qs-note" role="alert" style={{ padding: "0 0 6px", color: "var(--qs-warn)" }}>{runNote}</div>}
      {groups.map((g) => {
        const n = g.rows.length;
        const shown = openG[g.uid] ? g.rows : g.rows.slice(0, HELD_GROUP_FOLD);
        const run = prog && prog.uid === g.uid ? prog : null;
        return (
          <div key={`g${g.uid}`} style={{ padding: "2px 0 8px" }}>
            <QsRow first title={g.who} desc={run ? tf("已确认 {a} / {n}", { a: run.done, n: run.total }) : tf("TA 名下 {n} 位客户待确认", { n })}
              right={<QsBtn sm kind="pri" disabled={busy} onClick={() => void confirmGroup(g)}>
                {n > HELD_GROUP_MAX ? tf("确认前 {n} 位", { n: HELD_GROUP_MAX }) : tf("确认这 {n} 位都由 TA 负责", { n })}</QsBtn>} />
            <div style={{ paddingLeft: 14 }}>
              {shown.map((h, i) => heldRow(h, i))}
              {n > HELD_GROUP_FOLD && <div style={{ padding: "4px 0 0" }}><QsLink onClick={() => setOpenG({ ...openG, [g.uid]: !openG[g.uid] })}>
                {openG[g.uid] ? t("收起") : tf("展开全部 {n} 位", { n })}</QsLink></div>}
            </div>
          </div>
        );
      })}
      {loose.map((h, i) => heldRow(h, i))}
      {heldMore > 0 && <div className="qs-note" style={{ padding: "6px 0 0" }}>{tf("另有 {n} 条没列出来，处理完上面这些会接着出现", { n: heldMore })}</div>}
    </div>
  );
  return (
    <QsCard title={t("CRM 负责人对应")} sub={t("CRM 里的每位负责人对到本公司的哪个账号：能按工号、登录邮箱、姓名或部门分清的会自动对上，分不清的在这里选一次；对上之后只认这一对编号，CRM 里改名字、换邮箱都不影响")}>
      {fail !== null ? <LoadFail msg={fail} onRetry={() => void load()} />
        : data == null ? [0, 1].map((i) => <QsSkelRow key={i} i={i} />)
          : !items.length ? (heldBlock || <div className="qs-note" style={{ padding: "10px 0" }}>{t("还没有从 CRM 同步来的负责人")}</div>)
            : <>
              {data.unmatched > 0 && <div className="qs-note" style={{ paddingBottom: 6 }}>{t("还没对上的")}: {data.unmatched}</div>}
              {items.map((it, i) => {
                const { same, list } = pickList(it);
                const picked = it.uid && it.how !== "matched" ? String(it.uid) : "";
                const crm = [it.owner_email && it.owner_name ? String(it.owner_email) : "", it.owner_dept ? td(String(it.owner_dept)) : ""].filter(Boolean).join(" · ");
                const acct = it.uid ? acctText({ user_id: it.uid, name: it.name, dept: it.dept, account: it.account }) : "";
                return (
                  <QsRow key={`${it.source}|${it.owner}`} i={i} first={i === 0}
                    title={<>{crmName(it)} <span style={{ marginLeft: 6 }}><QsPill tone={it.uid ? "ok" : "off"}>{howText(it)}</QsPill></span></>}
                    desc={<>{`${td(String(it.source_label || ""))} · ${t("名下客户")} ${it.customers}${crm ? ` · ${crm}` : ""}`}
                      {it.uid ? <><br />{`${t("对到的账号")}${colon()}${acct}`}</> : null}</>}
                    why={!it.uid && same.size > 0 ? tf("有 {n} 位成员和 TA 名字相同，请选一位", { n: same.size }) : undefined}
                    right={<select className="qs-input" aria-label={t("对到哪位成员")} disabled={busy} value={picked}
                      onChange={(e) => void bind(it, e.target.value)}>
                      <option value="">{it.how === "matched" ? t("自动（按姓名 / 邮箱）") : t("不对应")}</option>
                      {picked && !list.some((m) => String(m.user_id) === picked) && <option value={picked}>{acct}</option>}
                      {list.map((m) => <option key={m.user_id} value={m.user_id}>{acctText(m)}{same.has(Number(m.user_id)) ? ` · ${t("名字相同")}` : ""}</option>)}
                    </select>} />
                );
              })}
              {heldBlock}
            </>}
    </QsCard>
  );
}

function RulesCard({ demo, ping, isBoss }: { demo?: boolean; ping: Notify; isBoss: boolean }) {
  const [data, setData] = useState<any>(demo ? { rules: [], floor: "" } : null);
  const [fail, setFail] = useState<string | null>(null);
  const [type, setType] = useState<"authority" | "evidence">("authority");
  const [target, setTarget] = useState("status");
  const [src, setSrc] = useState("doc");
  const [kind, setKind] = useState("");
  const [step, setStep] = useState("accepted");
  const [doc, setDoc] = useState("acceptance_form");
  const [note, setNote] = useState("");
  const load = useCallback(async () => {
    if (demo) return;
    try { setData(await bvApi.rules()); setFail(null); } catch (e: any) { setFail(loadErrMsg(e)); }
  }, [demo]);
  useEffect(() => { void load(); }, [load]);
  const add = async () => {
    if (demo) return;
    const rule = type === "authority" ? { type, field: target, prefer: [src], kind, note } : { type, step, require: [doc], kind, note };
    try { await bvApi.addRule(rule); ping(t("已生效")); setNote(""); void load(); }
    catch (e: any) { ping(td(String(e?.detail || t("没办成，请稍后再试")))); }
  };
  const off = async (id: number) => {
    if (!(await uiConfirm(t("停用这条规矩？停用后这一项回到平台默认的依据顺序。")))) return;
    try { await bvApi.disableRule(id); ping(t("已停用")); void load(); } catch (e: any) { ping(td(String(e?.detail || t("没办成，请稍后再试")))); }
  };
  return (
    <QsCard title={t("公司规矩")} sub={t("在平台底线之内，定「某一项以谁为准」「某一步要什么凭证」")}>
      {fail !== null ? <LoadFail msg={fail} onRetry={() => void load()} /> : data == null ? <QsSkelRow i={0} /> : (
        <>
          {data.floor && <div className="qs-note" style={{ paddingBottom: 6 }}>{td(String(data.floor))}</div>}
          {!(data.rules || []).length ? <div className="qs-note" style={{ padding: "8px 0" }}>{t("还没有公司规矩（按平台默认）")}</div>
            : (data.rules || []).map((r: any, i: number) => (
              <QsRow key={r.id} i={i} first={i === 0} title={td(String(r.note || r.text || ""))} desc={r.note ? td(String(r.text || "")) : ""}
                right={isBoss ? <QsBtn sm onClick={() => void off(r.id)}>{t("停用")}</QsBtn> : undefined} />
            ))}
          {isBoss && (
            <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center", paddingTop: 10 }}>
              <SegSlide size="sm" value={type} options={[["authority", t("以谁为准")], ["evidence", t("要什么凭证")]]} onChange={(v) => setType(v as any)} label={t("规矩类型")} />
              {type === "authority" ? (<>
                <select className="qs-input" aria-label={t("哪一项")} value={target} onChange={(e) => setTarget(e.target.value)}>
                  {RULE_TARGETS.map(([k, l]) => <option key={k} value={k}>{t(l)}</option>)}
                </select>
                <select className="qs-input" aria-label={t("以哪个来源为准")} value={src} onChange={(e) => setSrc(e.target.value)}>
                  {RULE_SOURCES.map(([k, l]) => <option key={k} value={k}>{t(l)}</option>)}
                </select>
              </>) : (<>
                <select className="qs-input" aria-label={t("哪一步")} value={step} onChange={(e) => { setStep(e.target.value); setDoc((DOC_KINDS[e.target.value] || [["", ""]])[0][0]); }}>
                  {EV_STEPS.map(([k, l]) => <option key={k} value={k}>{t(l)}</option>)}
                </select>
                <select className="qs-input" aria-label={t("只认")} value={doc} onChange={(e) => setDoc(e.target.value)}>
                  {(DOC_KINDS[step] || []).map(([k, l]) => <option key={k} value={k}>{t(l)}</option>)}
                </select>
              </>)}
              <select className="qs-input" aria-label={t("适用于")} value={kind} onChange={(e) => setKind(e.target.value)}>
                {KINDS.map(([k, l]) => <option key={k} value={k}>{k ? t(l) : t("所有类别")}</option>)}
              </select>
              <input className="qs-input" style={{ flex: "1 1 160px" }} value={note} maxLength={120} placeholder={t("备注（如：项目状态以验收单为准）")} onChange={(e) => setNote(e.target.value)} />
              <QsBtn sm kind="pri" onClick={() => void add()}>{t("加这条规矩")}</QsBtn>
            </div>
          )}
        </>
      )}
    </QsCard>
  );
}

function SettingsCard({ demo, ping, isBoss, onSaved }: { demo?: boolean; ping: Notify; isBoss: boolean; onSaved: () => void }) {
  const [st, setSt] = useState<any>(demo ? { legal_entities: [], source_map: {}, base_currency: "", fx: { rates: {} } } : null);
  const [fail, setFail] = useState<string | null>(null);
  const [rows, setRows] = useState<any[]>([]);
  const [maps, setMaps] = useState<Array<[string, string]>>([]);
  const [rates, setRates] = useState<Array<[string, string]>>([]);
  const [base, setBase] = useState("");
  const load = useCallback(async () => {
    if (demo) return;
    try {
      const r = await bvApi.settings();
      const s = r.settings || {};
      setSt(s); setFail(null);
      setRows((s.legal_entities || []).map((x: any) => ({ ...x })));
      setMaps(Object.entries(s.source_map || {}) as Array<[string, string]>);
      setRates(Object.entries((s.fx || {}).rates || {}).map(([c, v]) => [c, String(v)] as [string, string]));
      setBase(s.base_currency || "");
    } catch (e: any) { setFail(loadErrMsg(e)); }
  }, [demo]);
  useEffect(() => { void load(); }, [load]);
  const save = async () => {
    if (demo) return;
    const body = { legal_entities: rows.filter((r) => r.key || r.name), source_map: Object.fromEntries(maps.filter(([p, k]) => p && k)),
      default_entity: st?.default_entity || "", base_currency: base.trim().toUpperCase(),
      fx: { rates: Object.fromEntries(rates.filter(([c, v]) => c && v).map(([c, v]) => [c.trim().toUpperCase(), Number(v)])), as_of: new Date().toISOString().slice(0, 10) } };
    try { await bvApi.saveSettings(body); ping(t("已保存")); void load(); onSaved(); }
    catch (e: any) { ping(td(String(e?.detail || t("没办成，请稍后再试")))); }
  };
  const ro = !isBoss;
  return (
    <QsCard title={t("集团主体与汇率")} sub={t("多个子公司 / 国家时：哪个系统属于哪个主体；合并看时只按这里填的汇率换算，没填就按币种分列")}>
      {fail !== null ? <LoadFail msg={fail} onRetry={() => void load()} /> : st == null ? <QsSkelRow i={0} /> : (
        <div style={{ display: "grid", gap: 8, padding: "2px 0 6px" }}>
          <div style={{ fontSize: 13, color: "var(--qs-ink2)" }}>{t("主体")}</div>
          {!rows.length && <div className="qs-note">{t("还没有设主体（只有一家公司时不用设）")}</div>}
          {rows.map((r, i) => (
            <div key={i} style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
              <input className="qs-input" style={{ width: 90 }} disabled={ro} value={r.key || ""} placeholder={t("代号（如 cn）")} onChange={(e) => setRows(rows.map((x, j) => j === i ? { ...x, key: e.target.value } : x))} />
              <input className="qs-input" style={{ flex: "1 1 140px" }} disabled={ro} value={r.name || ""} placeholder={t("名称（如 中国公司）")} onChange={(e) => setRows(rows.map((x, j) => j === i ? { ...x, name: e.target.value } : x))} />
              <input className="qs-input" style={{ width: 90 }} disabled={ro} value={r.currency || ""} placeholder={t("币种（如 CNY）")} onChange={(e) => setRows(rows.map((x, j) => j === i ? { ...x, currency: e.target.value } : x))} />
              {!ro && <QsBtn sm onClick={() => setRows(rows.filter((_, j) => j !== i))}>{t("删除")}</QsBtn>}
            </div>
          ))}
          {!ro && <div><QsBtn sm onClick={() => setRows([...rows, { key: "", name: "", currency: "" }])}>{t("加一个主体")}</QsBtn></div>}
          <div style={{ fontSize: 13, color: "var(--qs-ink2)", marginTop: 4 }}>{t("系统属于哪个主体")}</div>
          {maps.map(([p, k], i) => (
            <div key={i} style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
              <input className="qs-input" style={{ flex: "1 1 160px" }} disabled={ro} value={p} placeholder={t("系统（如 erp:kingdee）")} onChange={(e) => setMaps(maps.map((x, j) => j === i ? [e.target.value, x[1]] : x))} />
              <input className="qs-input" style={{ width: 110 }} disabled={ro} value={k} placeholder={t("主体代号")} onChange={(e) => setMaps(maps.map((x, j) => j === i ? [x[0], e.target.value] : x))} />
              {!ro && <QsBtn sm onClick={() => setMaps(maps.filter((_, j) => j !== i))}>{t("删除")}</QsBtn>}
            </div>
          ))}
          {!ro && <div><QsBtn sm onClick={() => setMaps([...maps, ["", ""]])}>{t("加一条")}</QsBtn></div>}
          <div style={{ fontSize: 13, color: "var(--qs-ink2)", marginTop: 4 }}>{t("本位币与汇率（1 单位外币折合多少本位币）")}</div>
          <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
            <input className="qs-input" style={{ width: 110 }} disabled={ro} value={base} placeholder={t("本位币（如 CNY）")} onChange={(e) => setBase(e.target.value)} />
          </div>
          {rates.map(([c, v], i) => (
            <div key={i} style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
              <input className="qs-input" style={{ width: 90 }} disabled={ro} value={c} placeholder={t("币种（如 MYR）")} onChange={(e) => setRates(rates.map((x, j) => j === i ? [e.target.value, x[1]] : x))} />
              <input className="qs-input" style={{ width: 110 }} disabled={ro} value={v} inputMode="decimal" placeholder={t("汇率")} onChange={(e) => setRates(rates.map((x, j) => j === i ? [x[0], e.target.value] : x))} />
              {!ro && <QsBtn sm onClick={() => setRates(rates.filter((_, j) => j !== i))}>{t("删除")}</QsBtn>}
            </div>
          ))}
          {!ro && <div style={{ display: "flex", gap: 8 }}><QsBtn sm onClick={() => setRates([...rates, ["", ""]])}>{t("加一个汇率")}</QsBtn>
            <QsBtn sm kind="pri" onClick={() => void save()}>{t("保存")}</QsBtn></div>}
          {ro && <div className="qs-note">{t("只有老板能改这里")}</div>}
        </div>
      )}
    </QsCard>
  );
}
