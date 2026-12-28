// 组织架构（数据·审批按上级逐级走 + 审批设置·额度内免审批开关）部门树、给人设主上级 / 第二上级 / 部门 / 职务；导入管理
// 后台导出的表格四步：选来源（写清那家后台在哪导出）→ 上传 →对列确认（前 5 行预览）→ 看差异并逐条处理冲突 → 确认生效 /
// 撤销。我们不连任何一家的接口，只读老板上传的这一份表格。只被 2.0 外壳（LiquidApp「员工与权限」）引用；两壳拷贝（
// LiquidModules / ModuleDetail）不碰。后端 /api/dashboard/org/*（poc_pharma/org_api.py）：写操作与导入只老板且要再验身
// （api 层 withReauth）；旧后端 404 → 提示升级。管理员范围是子部门时，父部门不在返回里的部门也当根（原来整棵树空白）；
// 改名 / 移动改成应用内输入与部门下拉（桌面端 Electron 没有 window.prompt）；确认一律 uiConfirm；管理员只看到自己用得了
// 的按钮、保存某人只发改过的项（范围外的现上级显示为灰掉的一项、不会被带上去）；读不到如实说 + 重试；导入确认页按实际行
// 为写，生效后列出改派了几张单、收回了几项；变更记录入口。
import { useEffect, useMemo, useState } from "react";
import { api } from "./api";
import { uiConfirm } from "./confirm";
import { t, td, tf } from "./i18n";
import { LoadFail, loadErrMsg } from "./panelState";
import { ScanLine } from "./ScanBadge";

type Dept = { dept_id: number; name: string; parent_id: number | null; path: string; members: number };
type Person = {
  person_id: number; name: string; dept_id: number | null; title: string; status: string; placeholder: boolean;
  is_boss: boolean; user_id?: number | null; manager_person_id?: number | null; dotted_person_id?: number | null;
  account_disabled?: boolean; manager_vacant?: boolean; acting_manager?: string;
};
type Tree = {
  enabled: boolean; is_boss: boolean; departments: Dept[]; people: Person[];
  unassigned?: { user_id: number; name: string; is_boss: boolean; account_disabled: boolean }[];
  stats?: { people: number; placeholders: number; departments: number };
  settings?: { route_mode?: string; step_timeout_h?: number; self_quota_autopass?: boolean;
    superiors_can_grant?: boolean; superiors_can_delegate?: boolean };
  is_admin?: boolean; admin_scope?: { dept_ids?: number[]; can_edit_org?: boolean; can_import?: boolean };
  me?: number | null;
};
type EditVals = { dept_id: number | null; manager_person_id: number | null; dotted_person_id: number | null; title: string; status: string };
type Edit = EditVals & { person_id?: number; user_id?: number; name: string; is_boss: boolean; orig?: EditVals };
type DeptEdit = { id: number; mode: "rename" | "move"; name: string; parent: string };
type Imp = { step: number; platform: string; up?: any; cmap: Record<string, string>; plan?: any; batch?: number;
  excluded: Set<string>; disable: Set<number>; result?: any; opts: Record<string, any> };

const PLATFORMS: Array<[string, string, string]> = [
  ["feishu", "飞书", "管理后台 → 组织架构 → 成员与部门 → 成员 → 右上角「批量导入 / 导出」→ 导出成员"],
  ["wecom", "企业微信", "管理后台 → 通讯录 → 「批量导入 / 导出」→ 导出成员"],
  ["dingtalk", "钉钉", "管理后台（oa.dingtalk.com）→ 通讯录 → 内部通讯录管理 → 「批量导入 / 导出」→ 导出"],
  ["other", "其他表格", "任何一份带「姓名」这一列的 Excel（.xlsx）或 CSV 表格"],
];
const FIELDS: Array<[string, string]> = [
  ["name", "姓名"], ["key", "唯一标识（用户ID / 账号 / 工号）"], ["mobile", "手机"], ["email", "邮箱"],
  ["dept", "部门"], ["main_dept", "主部门"], ["manager", "直属上级"], ["dept_head", "部门主管"],
  ["title", "职务"], ["status", "状态"],
];
const STATUS_CN: Record<string, string> = { preview: "预览中", applied: "已生效", discarded: "已放弃", expired: "已过期", undone: "已撤销" };
const CONF_CN: Record<string, string> = {
  missing: "上级对不上", two: "一人两上级", dupname: "同名多人", self: "上级是自己", cycle: "循环上级",
  acct: "一个账号对上多行", dup: "组织里同一个人对上多行", boss: "老板被设了上级（已忽略）",
};
const ANY_ROW = new Set(["missing", "self", "dupname"]);
const MAXSHOW = 300;
// 变更记录（GET /org/changes·读留痕里的 org_* / quota_* / grant_* / delegation_* / exception_* 事件）→ 人话。先精确、再按前缀。
const CHANGE_CN: Array<[string, string]> = [
  ["org_dept_create", "新建部门"], ["org_dept_rename", "部门改名"], ["org_dept_move", "移动部门"], ["org_dept_archive", "撤销部门"],
  ["org_dept_head", "设部门主管"], ["org_dept_", "部门变动"], ["org_person_set", "修改成员"], ["org_import_upload", "上传导入表格"],
  ["org_import_apply", "导入生效"], ["org_import_undo", "撤销导入"], ["org_import_discard", "放弃导入"], ["org_import_", "调整导入"],
  ["org_settings_set", "修改审批设置"], ["org_admin_set", "指定或修改管理员"], ["org_admin_revoked", "收回管理员"], ["org_revoke_", "一键收回"],
  ["quota_set", "修改额度"], ["quota_", "额度变动"], ["grant_capability_set", "上级或管理员设能力"], ["grant_quota_set", "上级或管理员设额度"],
  ["grant_revoked", "收回下发"], ["grant_", "下发变动"], ["delegation_created", "新建代批"], ["delegation_extended", "修改代批时间"],
  ["delegation_revoked", "收回代批"], ["delegation_", "代批变动"], ["exception_opened", "开临时破例"], ["exception_used", "用了临时破例"],
  ["exception_expired", "临时破例到期"], ["exception_revoked", "收回临时破例"], ["exception_", "临时破例变动"],
  // 自动化治理：审批规则 / 动作分级 / 大额线 / 熔断 / 一句话改规矩
  ["org_approval_rule_add", "新增审批规则"], ["org_approval_rule_set", "修改审批规则"], ["org_approval_rule_disable", "停用审批规则"],
  ["org_action_risk_set", "调整自动化分级"], ["org_risk_line_set", "调整大额审批线"], ["org_auto_breaker_pause", "自动操作被暂停"],
  ["org_auto_breaker_resume", "恢复自动操作"], ["org_auto_breaker_caps", "调整自动操作上限"], ["org_rule_by_chat", "在对话里改规矩"],
  ["org_company_rule_add", "新增公司规矩"],
];
const changeLabel = (ev: string) => (CHANGE_CN.find(([k]) => (k.endsWith("_") ? ev.startsWith(k) : ev === k))?.[1] || "组织与权限变动");

export default function OrgPanel({ T, dark, demo, Section, Btn2, ping }: {
  T: any; dark: boolean; demo: boolean; Section: any; Btn2: any; ping: (m: string) => void;
}) {
  const [tree, setTree] = useState<Tree | null>(null);
  const [outdated, setOutdated] = useState(false);
  const [fail, setFail] = useState<string | null>(null);   // 读不到（非 404）：后端说明（可空）
  const [deptEdit, setDeptEdit] = useState<DeptEdit | null>(null);
  const [changes, setChanges] = useState<any[] | null>(null);
  const [showChanges, setShowChanges] = useState(false);
  const [open, setOpen] = useState<Set<number>>(new Set());
  const [showLeft, setShowLeft] = useState(false);
  const [edit, setEdit] = useState<Edit | null>(null);
  const [newDept, setNewDept] = useState<{ parent: number | null; name: string } | null>(null);
  const [imp, setImp] = useState<Imp | null>(null);
  const [batches, setBatches] = useState<any[]>([]);
  const [busy, setBusy] = useState(false);

  const load = () => {
    if (demo) return;
    setFail(null);
    api.orgTree().then((r: any) => { setTree(r); setOutdated(false); })
      .catch((e: any) => { if (e?.status === 404) setOutdated(true); else setFail(loadErrMsg(e)); setTree(null); });
    api.orgImportBatches().then((r: any) => setBatches(r?.items || [])).catch(() => setBatches([]));
  };
  useEffect(load, [demo]);

  const run = async (fn: () => Promise<any>, ok?: string): Promise<any> => {
    if (busy) return null;
    setBusy(true);
    try { const r = await fn(); if (ok) ping(ok); return r; }
    catch (e: any) { if (!e?.cancelled) ping(td(e?.detail || t("保存失败，请重试"))); return null; }
    finally { setBusy(false); }
  };

  const people = tree?.people || [];
  const depts = tree?.departments || [];
  const byId = useMemo(() => new Map(people.map((p) => [p.person_id, p])), [people]);
  // 父部门不在这次返回里（管理员只拿到自己范围里的部门）→ 当根显示，不然整棵树空白
  const kids = useMemo(() => {
    const ids = new Set(depts.map((d) => d.dept_id));
    const m = new Map<number | null, Dept[]>();
    for (const d of depts) { const k = d.parent_id != null && ids.has(d.parent_id) ? d.parent_id : null; m.set(k, [...(m.get(k) || []), d]); }
    return m;
  }, [depts]);
  const isBoss = !!tree?.is_boss;
  const canEdit = isBoss || !!tree?.admin_scope?.can_edit_org;      // 管理员要老板勾了「可编辑组织架构」
  const canImport = isBoss || !!tree?.admin_scope?.can_import;
  const editable = (p: Person) => canEdit && (isBoss || (!p.is_boss && p.person_id !== tree?.me));   // 管理员不能改自己和老板
  const active = people.filter((p) => p.status === "active");
  const sel = { height: 30, borderRadius: 8, border: `1px solid ${dark ? "rgba(255,255,255,.2)" : "#dcd8e6"}`, background: "transparent",
    color: T.body, padding: "0 8px", fontSize: 13, maxWidth: 260 } as const;
  const muted = { fontSize: 12.5, color: T.ink3 } as const;
  const link = (label: string, fn: () => void, danger?: boolean) => (
    <button type="button" className={dark ? undefined : "qk-link"} onClick={fn} disabled={busy}
      style={{ fontSize: 12, color: danger ? "#c2410c" : T.acc, cursor: busy ? "default" : "pointer", whiteSpace: "nowrap",
        background: "none", border: "none", padding: 0, fontFamily: "inherit" }}>{t(label)}</button>
  );
  const pname = (id: number | null | undefined) => (id != null ? byId.get(id)?.name || "" : "");
  const [hours, setHours] = useState<string>("");

  // ── 审批设置：审批方式 逐级 / 直达；超时自动上送（小时·0=只催办）──────────
  const settingsBlock = () => {
    const st = tree?.settings || {};
    const mode = String(st.route_mode || "stepwise");
    const h = hours !== "" ? hours : String(st.step_timeout_h ?? 48);
    const save = async (b: Record<string, any>) => {
      const r = await run(() => api.orgSetSettings(b), t("已保存"));
      if (r) { setHours(""); load(); }
    };
    const auto = !!st.self_quota_autopass;
    // 二选一的小按钮（原 <span onClick> → button + aria-pressed，键盘与读屏都能用）
    const choice = (on: boolean, label: string, fn: () => void) => (
      <button type="button" aria-pressed={on} disabled={busy} onClick={() => (!on && !busy ? fn() : undefined)} className={dark ? undefined : "qk-link"}
        style={{ fontSize: 12.5, padding: "2px 10px", borderRadius: 8, cursor: on || busy ? "default" : "pointer", background: "transparent",
          fontFamily: "inherit", border: `1px solid ${on ? T.acc : "rgba(0,0,0,.12)"}`, color: on ? T.acc : T.body, fontWeight: on ? 600 : 400 }}>{t(label)}</button>
    );
    const autoOpt = (v: boolean, label: string) => choice(v === auto, label, () => void save({ self_quota_autopass: v }));
    const opt = (k: string, label: string) => choice(k === mode, label, () => void save({ route_mode: k }));
    return (
      <div style={{ borderTop: T.rowLine, padding: "8px 4px", marginTop: 4 }}>
        <div style={{ fontSize: 13.5, fontWeight: 600, padding: "2px 0 6px" }}>{t("审批设置")}</div>
        <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap", fontSize: 13 }}>
          <span>{t("审批方式")}</span>{opt("stepwise", "逐级")}{opt("direct", "直达")}
        </div>
        <div style={{ ...muted, padding: "4px 0 8px" }}>{t(mode === "direct"
          ? "直达：直接交给额度够批这一单的那一级（谁的额度都不够就到老板），中间的上级只收一条知会。"
          : "逐级：先到直属上级，额度不够就「同意并上送」，到额度够的那一级终审（算不出数的单最后由老板终审）；任何一级都能驳回，老板随时能直接批。")}</div>
        <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap", fontSize: 13 }}>
          <span>{t("超时自动上送（小时·0=只催办）")}</span>
          <input type="number" min={0} max={720} value={h} onChange={(e) => setHours(e.target.value)} aria-label={t("超时自动上送（小时·0=只催办）")}
            style={{ width: 72, height: 26, borderRadius: 8, border: "1px solid rgba(0,0,0,.12)", padding: "0 8px", fontSize: 13, background: "transparent", color: T.body }} />
          {hours !== "" && Number(hours) !== Number(st.step_timeout_h ?? 48) && (
            <Btn2 primary onClick={() => { const n = Math.round(Number(hours)); if (Number.isFinite(n) && n >= 0 && n <= 720) void save({ step_timeout_h: n }); else ping(t("超时小时数要在 0 到 720 之间")); }}>{t("保存")}</Btn2>)}
        </div>
        <div style={{ ...muted, padding: "4px 0 0" }}>{t("当前这一级挂满 24 小时先催他一次；到了这个小时数还没处理，自动交给再上一级（只对按上级走的单）。")}</div>
        {/* 额度内免审批（出厂关·只认金额线·关键词永不免·照样留一张单） */}
        <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap", fontSize: 13, paddingTop: 10 }}>
          <span>{t("额度内免审批")}</span>{autoOpt(false, "关（出厂）")}{autoOpt(true, "开")}
        </div>
        <div style={{ ...muted, padding: "4px 0 0" }}>{t("打开后：员工在老板给的「单笔成交金额」额度内、只因金额达到大额审批线被拦下的那句话直接放行，照样留一张「额度内自动通过」的单可查。只认金额线——话里有任何关键词（特批、返点、回扣、受管制品类……）永远照常走审批。出厂关闭。")}</div>
        {/* 上级可给下属开关能力 / 设额度、上级可自己指定代批人（都出厂关） */}
        {([["superiors_can_grant", "上级可给下属开关能力 / 设额度", "打开后：上级可以给自己团队里的人单独开关能力、设额度——只能开他自己有的、额度不超过他自己此刻的；老板直接设过的那一项上级改不了。关上以后上级不能再改（已经设的照旧算，可在「管理员与一键收回」里收回）。"],
          ["superiors_can_delegate", "上级可自己指定代批人", "打开后：有下属的上级可以把自己的审批交给别人一段时间（默认 30 天、最长 90 天）；老板随时都能给任何人设代批。"]] as Array<[string, string, string]>).map(([k, label, note]) => {
          const on = !!(st as any)[k];
          const o = (v: boolean, l: string) => choice(v === on, l, () => void save({ [k]: v }));
          return (
            <div key={k} data-org-setting={k}>
              <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap", fontSize: 13, paddingTop: 10 }}>
                <span>{t(label)}</span>{o(false, "关（出厂）")}{o(true, "开")}
              </div>
              <div style={{ ...muted, padding: "4px 0 0" }}>{t(note)}</div>
            </div>
          );
        })}
      </div>
    );
  };

  // ── 人：编辑 ─────────────────────────────────────────────────────────────────────────
  const startEdit = (p: Person) => {
    const v: EditVals = { dept_id: p.dept_id ?? null, manager_person_id: p.manager_person_id ?? null,
      dotted_person_id: p.dotted_person_id ?? null, title: p.title || "", status: p.status };
    setEdit({ person_id: p.person_id, name: p.name, is_boss: p.is_boss, ...v, orig: v });
  };
  // 只发改过的项：原来整份都发——管理员改某人的职务也会把范围外的现上级一起带上去 → 403
  const saveEdit = async () => {
    if (!edit) return;
    if (!isBoss && edit.dept_id == null) { ping(t("请先选一个部门")); return; }
    const keys: Array<keyof EditVals> = edit.is_boss ? ["dept_id", "title"] : ["dept_id", "title", "manager_person_id", "dotted_person_id", "status"];
    const body: any = edit.person_id ? { person_id: edit.person_id } : { user_id: edit.user_id };
    for (const k of keys) if (!edit.orig || edit[k] !== edit.orig[k]) body[k] = edit[k];
    if (Object.keys(body).length === 1) { setEdit(null); return; }   // 什么都没改
    const r = await run(() => api.orgSetPerson(body));
    if (r) {
      const n = Number(r?.effects?.approvals_rerouted || 0);
      ping(n > 0 ? tf("已保存 · 在途审批单重新分派 {n} 张", { n }) : t("已保存"));
      setEdit(null); load();
    }
  };
  // 现值不在可选项里（管理员范围外的上级 / 部门、已离开的上级）→ 显示成灰掉的一项：看得到、选不回来、不改就不发
  const keepOpt = (id: number | null, inList: boolean, label: string) =>
    id == null || inList ? null : <option value={id} disabled>{label}</option>;
  const mgrLabel = (id: number | null) => {
    const p0 = id != null ? byId.get(id) : undefined;
    return p0 ? `${p0.name}（${t(p0.status === "left" ? "已离开" : "不可选")}）` : t("现上级不在你的管理范围（保持不变）");
  };
  const rowLabel = { flex: "0 0 84px", color: T.ink2 } as const;
  const rowStyle = { display: "flex", alignItems: "center", gap: 10, fontSize: 13, flexWrap: "wrap", minWidth: 0 } as const;
  const editor = (e: Edit) => (
    <div style={{ margin: "4px 0 10px", padding: "12px 14px", borderRadius: 12, background: dark ? "rgba(255,255,255,.04)" : "#f7f6fa",
      display: "grid", gap: 10 }}>
      <div style={{ fontSize: 13.5, fontWeight: 600 }}>{e.name}{e.is_boss ? ` · ${t("老板永远在最上面")}` : ""}</div>
      <label style={rowStyle}>
        <span style={rowLabel}>{t("部门")}</span>
        <select value={e.dept_id ?? ""} onChange={(ev) => setEdit({ ...e, dept_id: ev.target.value ? Number(ev.target.value) : null })} style={{ ...sel, minWidth: 0 }}>
          {/* 管理员不能把人放到「不在任何部门」（那就出了范围）：只当占位、选不了 */}
          <option value="" disabled={!isBoss}>{isBoss ? t("不在任何部门") : t("选一个部门")}</option>
          {keepOpt(e.dept_id, e.dept_id == null || depts.some((d) => d.dept_id === e.dept_id), t("所在部门不在你的管理范围（保持不变）"))}
          {depts.map((d) => <option key={d.dept_id} value={d.dept_id}>{d.path}</option>)}
        </select>
      </label>
      {!e.is_boss && (<>
        <label style={rowStyle}>
          <span style={rowLabel}>{t("主上级")}</span>
          <select value={e.manager_person_id ?? ""} onChange={(ev) => setEdit({ ...e, manager_person_id: ev.target.value ? Number(ev.target.value) : null })} style={{ ...sel, minWidth: 0 }}>
            <option value="">{t("直接向老板汇报")}</option>
            {keepOpt(e.manager_person_id, active.some((p) => p.person_id === e.manager_person_id), mgrLabel(e.manager_person_id))}
            {active.filter((p) => p.person_id !== e.person_id).map((p) => <option key={p.person_id} value={p.person_id}>{p.name}{p.title ? ` · ${p.title}` : ""}</option>)}
          </select>
        </label>
        <label style={rowStyle}>
          <span style={rowLabel}>{t("第二上级")}</span>
          <select value={e.dotted_person_id ?? ""} onChange={(ev) => setEdit({ ...e, dotted_person_id: ev.target.value ? Number(ev.target.value) : null })} style={{ ...sel, minWidth: 0 }}>
            <option value="">{t("没有")}</option>
            {keepOpt(e.dotted_person_id, active.some((p) => p.person_id === e.dotted_person_id), mgrLabel(e.dotted_person_id))}
            {active.filter((p) => p.person_id !== e.person_id && p.person_id !== e.manager_person_id).map((p) => <option key={p.person_id} value={p.person_id}>{p.name}</option>)}
          </select>
          <span style={muted}>{t("只记录、只展示")}</span>
        </label>
      </>)}
      <label style={rowStyle}>
        <span style={rowLabel}>{t("职务")}</span>
        <input value={e.title} maxLength={80} onChange={(ev) => setEdit({ ...e, title: ev.target.value })} style={{ ...sel, padding: "0 10px", width: 220, minWidth: 0 }} />
        <span style={muted}>{t("只展示，改它不改权限")}</span>
      </label>
      {!e.is_boss && e.person_id && (
        <label style={rowStyle}>
          <span style={rowLabel}>{t("状态")}</span>
          <select value={e.status} onChange={(ev) => setEdit({ ...e, status: ev.target.value })} style={{ ...sel, minWidth: 0 }}>
            <option value="active">{t("在职")}</option>
            <option value="left">{t("离开")}</option>
          </select>
          <span style={muted}>{t("只改组织状态，不停用 Lucia 账号")}</span>
        </label>
      )}
      <div style={{ display: "flex", gap: 10, flexWrap: "wrap" }}>
        <Btn2 primary onClick={saveEdit}>{t("保存")}</Btn2>
        <Btn2 onClick={() => setEdit(null)}>{t("取消")}</Btn2>
      </div>
    </div>
  );

  // ── 部门 ────────────────────────────────────────────────────────────────────────────
  const deptOp = async (body: any, ok: string) => { const r = await run(() => api.orgDept(body), ok); if (r) load(); return r; };
  // 改名 / 移动：应用内输入框与部门下拉（桌面端 Electron 没有 window.prompt，原来点了没反应）
  const moveTargets = (d: Dept) => depts.filter((x) => x.dept_id !== d.dept_id && !x.path.startsWith(d.path + " / "));
  const saveDeptEdit = async (d: Dept) => {
    if (!deptEdit) return;
    if (deptEdit.mode === "rename") {
      const nm = deptEdit.name.trim();
      if (!nm) { ping(t("部门名称不能为空")); return; }
      if (nm === d.name) { setDeptEdit(null); return; }
      if (await deptOp({ op: "rename", dept_id: d.dept_id, name: nm }, t("已改名"))) setDeptEdit(null);
      return;
    }
    if (deptEdit.parent === "" && !isBoss) { ping(t("请选一个上级部门")); return; }
    const parent = deptEdit.parent === "" || deptEdit.parent === "top" ? null : Number(deptEdit.parent);
    if (parent === (d.parent_id ?? null)) { setDeptEdit(null); return; }
    if (await deptOp({ op: "move", dept_id: d.dept_id, parent_id: parent }, t("已移动"))) setDeptEdit(null);
  };
  const deptEditor = (d: Dept) => deptEdit && deptEdit.id === d.dept_id && (
    <div style={{ display: "flex", gap: 8, alignItems: "center", padding: "4px 0 8px", flexWrap: "wrap" }}>
      {deptEdit.mode === "rename" ? (
        <input autoFocus value={deptEdit.name} maxLength={80} aria-label={t("新的部门名称")} placeholder={t("新的部门名称")}
          onChange={(ev) => setDeptEdit({ ...deptEdit, name: ev.target.value })}
          onKeyDown={(ev) => { if (ev.key === "Enter" && !(ev.nativeEvent as any).isComposing) void saveDeptEdit(d); else if (ev.key === "Escape") setDeptEdit(null); }}
          style={{ ...sel, padding: "0 10px", width: 220, minWidth: 0 }} />
      ) : (<>
        <span style={{ fontSize: 13, color: T.ink2 }}>{t("上级部门")}</span>
        <select autoFocus value={deptEdit.parent} aria-label={t("移到哪个部门下面")} onChange={(ev) => setDeptEdit({ ...deptEdit, parent: ev.target.value })}
          style={{ ...sel, minWidth: 0 }}>
          {/* 管理员不能把部门挪到最上一层（会出范围）：只给范围里的部门 */}
          {isBoss ? <option value="top">{t("最上一层")}</option> : <option value="" disabled>{t("选一个上级部门")}</option>}
          {moveTargets(d).map((x) => <option key={x.dept_id} value={x.dept_id}>{x.path}</option>)}
        </select>
      </>)}
      <Btn2 primary onClick={() => saveDeptEdit(d)}>{t(deptEdit.mode === "rename" ? "改名" : "移动")}</Btn2>
      <Btn2 onClick={() => setDeptEdit(null)}>{t("取消")}</Btn2>
    </div>
  );
  const renameDept = (d: Dept) => setDeptEdit(deptEdit?.id === d.dept_id && deptEdit.mode === "rename" ? null : { id: d.dept_id, mode: "rename", name: d.name, parent: "" });
  const moveDept = (d: Dept) => {
    const cur = d.parent_id != null && depts.some((x) => x.dept_id === d.parent_id) ? String(d.parent_id) : isBoss && d.parent_id == null ? "top" : "";
    setDeptEdit(deptEdit?.id === d.dept_id && deptEdit.mode === "move" ? null : { id: d.dept_id, mode: "move", name: d.name, parent: cur });
  };
  const archiveDept = async (d: Dept) => {
    if (await uiConfirm(tf("撤销部门「{x}」？撤销后不再显示（数据保留，可在导入撤销时恢复）", { x: d.name }))) {
      void deptOp({ op: "archive", dept_id: d.dept_id }, t("已撤销"));
    }
  };
  const personRow = (p: Person) => {
    const can = editable(p);
    const toggleEdit = () => (edit?.person_id === p.person_id ? setEdit(null) : startEdit(p));
    return (
    <div key={p.person_id}>
      <div onClick={can ? toggleEdit : undefined} role={can ? "button" : undefined} tabIndex={can ? 0 : undefined}
        aria-expanded={can ? edit?.person_id === p.person_id : undefined}
        onKeyDown={can ? (ev) => { if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); toggleEdit(); } } : undefined}
        style={{ display: "flex", alignItems: "center", gap: 8, padding: "6px 0 6px 4px", cursor: can ? "pointer" : "default", fontSize: 13.5,
          opacity: p.status === "left" ? 0.55 : 1, flexWrap: "wrap", minWidth: 0 }}>
        <span style={{ fontWeight: 500 }}>{p.name || t("（未命名）")}</span>
        {p.title && <span style={muted}>{p.title}</span>}
        {p.is_boss && <span style={{ ...muted, color: T.acc }}>{t("老板")}</span>}
        {p.placeholder && <span style={{ ...muted, color: "#b45309" }}>{t("占位·还没开账号")}</span>}
        {p.account_disabled && <span style={{ ...muted, color: "#c2410c" }}>{t("账号已停用")}</span>}
        {p.status === "left" && <span style={muted}>{t("已离开")}</span>}
        <span style={{ flex: 1 }} />
        {p.manager_person_id != null && <span style={muted}>{byId.has(p.manager_person_id)
          ? tf("上级：{x}", { x: pname(p.manager_person_id) }) : t("上级不在你的管理范围")}</span>}
        {p.manager_vacant && <span style={{ ...muted, color: "#b45309" }}>{p.acting_manager ? tf("上级已空缺，暂由 {x} 接手", { x: p.acting_manager }) : t("上级已空缺，暂由老板接手")}</span>}
      </div>
      {edit?.person_id === p.person_id && editor(edit)}
    </div>
    );
  };
  const membersOf = (did: number | null) => people.filter((p) => (p.dept_id ?? null) === did && (showLeft || p.status === "active"));
  const deptNode = (d: Dept, depth: number): any => {
    const isOpen = open.has(d.dept_id);
    const sub = kids.get(d.dept_id) || [];
    return (
      <div key={d.dept_id} style={{ marginLeft: depth ? 16 : 0, borderLeft: depth ? T.rowLine : "none", paddingLeft: depth ? 10 : 0 }}>
        <div style={{ display: "flex", alignItems: "center", gap: 10, padding: "8px 0", borderTop: depth ? "none" : T.rowLine, flexWrap: "wrap", minWidth: 0 }}>
          <button type="button" aria-expanded={isOpen} onClick={() => { const s = new Set(open); if (isOpen) s.delete(d.dept_id); else s.add(d.dept_id); setOpen(s); }}
            style={{ cursor: "pointer", fontSize: 14, fontWeight: 600, flex: "1 1 160px", minWidth: 0, textAlign: "left", background: "none", border: "none",
              padding: 0, color: "inherit", fontFamily: "inherit" }}>{isOpen ? "▾" : "▸"} {d.name}
            <span style={{ ...muted, fontWeight: 400, marginLeft: 8 }}>{tf("{n} 人", { n: d.members })}</span></button>
          {isOpen && canEdit && (<>
            {link("新建下级", () => setNewDept({ parent: d.dept_id, name: "" }))}
            {link("改名", () => renameDept(d))}
            {(isBoss || moveTargets(d).length > 0) && link("移动", () => moveDept(d))}
            {link("撤销", () => void archiveDept(d), true)}
          </>)}
        </div>
        {isOpen && (<>
          {deptEditor(d)}
          {newDept && newDept.parent === d.dept_id && newDeptForm()}
          {membersOf(d.dept_id).map(personRow)}
          {sub.map((x) => deptNode(x, depth + 1))}
        </>)}
      </div>
    );
  };
  const newDeptForm = () => newDept && (
    <div style={{ display: "flex", gap: 8, alignItems: "center", padding: "6px 0", flexWrap: "wrap" }}>
      <input autoFocus value={newDept.name} maxLength={80} placeholder={t("部门名称")} aria-label={t("部门名称")} onChange={(ev) => setNewDept({ ...newDept, name: ev.target.value })}
        style={{ ...sel, padding: "0 10px", width: 200, minWidth: 0 }} />
      <Btn2 primary onClick={async () => { if (newDept.name.trim()) { const r = await deptOp({ op: "create", name: newDept.name.trim(), parent_id: newDept.parent }, t("已新建")); if (r) setNewDept(null); } }}>{t("新建")}</Btn2>
      <Btn2 onClick={() => setNewDept(null)}>{t("取消")}</Btn2>
    </div>
  );

  // ── 导入 ────────────────────────────────────────────────────────────────────────────
  const startImport = () => setImp({ step: 1, platform: "feishu", cmap: {}, excluded: new Set(), disable: new Set(), opts: {} });
  const doUpload = async (file: File | undefined) => {
    if (!imp || !file) return;
    const r = await run(() => api.orgImportUpload(imp.platform, file));
    if (!r) return;
    if (r.resumed) ping(t("这份文件刚才传过，已回到那次预览"));
    setImp({ ...imp, up: r, batch: r.batch_id, cmap: r.column_map || r.guess || {}, plan: r.plan, step: r.plan ? 3 : 2 });
  };
  const doMap = async (extra?: Record<string, any>) => {
    if (!imp?.batch) return;
    const opts = { ...imp.opts, ...(extra || {}) };
    const r = await run(() => api.orgImportMap(imp.batch as number, { column_map: imp.cmap, ...opts }));
    if (r) setImp({ ...imp, opts, plan: r.plan, step: 3, excluded: new Set(), disable: new Set() });
  };
  const doResolve = async (row: string, choice: string) => {
    if (!imp?.batch || !choice) return;
    const r = await run(() => api.orgImportResolve(imp.batch as number, row, choice));
    if (r) setImp({ ...imp, plan: r.plan });
  };
  const doApply = async () => {
    if (!imp?.batch || busy) return;
    if (!(await uiConfirm(t(imp.disable.size
      ? "确认按勾选的差异更新组织架构？在途审批单会按新的上下级重新分派；勾了「一并停用」的账号会被停用，其他账号不新建、不停用，也不改任何人的角色。"
      : "确认按勾选的差异更新组织架构？在途审批单会按新的上下级重新分派；不会新建或停用任何账号，也不会改任何人的角色。")))) return;
    const r = await run(() => api.orgImportApply(imp.batch as number, [...imp.excluded], [...imp.disable]), t("组织架构已更新"));
    if (r) { setImp({ ...imp, result: r, step: 4 }); load(); }
  };
  const effectsText = (eff: any): string[] => {
    const out: string[] = [];
    const n = Number(eff?.approvals_rerouted || 0), m = Number(eff?.revoked || 0);
    if (n > 0) out.push(tf("在途审批单重新分派 {n} 张", { n }));
    if (m > 0) out.push(tf("收回了 {n} 项不再成立的能力、额度、代批或临时破例", { n: m }));
    return out;
  };
  const doUndo = async (batch: number) => {
    if (busy) return;
    if (!(await uiConfirm(t("撤销这次导入，把组织架构恢复到导入之前？在途审批单会按恢复后的上下级重新分派；已停用的账号不会自动恢复。")))) return;
    const r = await run(() => api.orgImportUndo(batch));
    if (r) {
      ping([t("已撤销这次导入"), ...effectsText(r?.effects)].join(" · "));
      if (imp) setImp(null);
      load();
    }
  };
  const doDiscard = async () => {
    if (imp?.batch && imp.step < 4) await run(() => api.orgImportDiscard(imp.batch as number));
    setImp(null); load();
  };
  const toggle = (id: string) => { if (!imp) return; const s = new Set(imp.excluded); if (s.has(id)) s.delete(id); else s.add(id); setImp({ ...imp, excluded: s }); };
  const toggleDisable = (uid: number) => { if (!imp) return; const s = new Set(imp.disable); if (s.has(uid)) s.delete(uid); else s.add(uid); setImp({ ...imp, disable: s }); };
  const checkRow = (id: string, body: any, extra?: any) => (
    <div key={id} style={{ display: "flex", alignItems: "center", gap: 8, padding: "5px 0", fontSize: 13, flexWrap: "wrap" }}>
      <input type="checkbox" checked={!imp?.excluded.has(id)} onChange={() => toggle(id)} aria-label={t("这一条生效")} />
      <span style={{ flex: "1 1 200px", minWidth: 0 }}>{body}</span>{extra}
    </div>
  );
  const arrow = (a: string, b: string) => `${a || t("（无）")} → ${b || t("（无）")}`;
  const group = (key: string, title: string, items: any[], render: (x: any) => any) => !items.length ? null : (
    <div key={key} style={{ padding: "8px 0", borderTop: T.rowLine }}>
      <div style={{ display: "flex", alignItems: "center", gap: 10, fontSize: 13.5, fontWeight: 600, paddingBottom: 4, flexWrap: "wrap" }}>
        <span style={{ flex: "1 1 160px", minWidth: 0 }}>{t(title)} <span style={{ ...muted, fontWeight: 400 }}>{items.length}</span></span>
        {link("全选", () => { if (!imp) return; const s = new Set(imp.excluded); items.forEach((x) => s.delete(x.id)); setImp({ ...imp, excluded: s }); })}
        {link("全不选", () => { if (!imp) return; const s = new Set(imp.excluded); items.forEach((x) => s.add(x.id)); setImp({ ...imp, excluded: s }); })}
      </div>
      {items.slice(0, MAXSHOW).map(render)}
      {items.length > MAXSHOW && <div style={muted}>{tf("只显示前 {n} 条，其余照常生效（可导出 CSV 查看）", { n: MAXSHOW })}</div>}
    </div>
  );
  const acctTag = (x: any) => x.account === "linked" ? <span style={{ ...muted, color: "#15803d" }}>{t("已对上账号")}</span>
    : x.account === "suggest" ? (<span style={{ display: "inline-flex", gap: 8, alignItems: "center" }}>
        <span style={{ ...muted, color: "#b45309" }}>{tf("可能是账号「{x}」（按姓名·请确认）", { x: x.suggest })}</span>
        {link("对上", () => void doResolve(`link:${x.row}`, "link"))}
      </span>)
    : <span style={muted}>{t("占位·还没开账号")}</span>;
  const wizard = (im: Imp) => {
    const plan = im.plan;
    const up = im.up;
    return (
      <div style={{ display: "grid", gap: 12 }}>
        <div style={{ display: "flex", gap: 14, rowGap: 4, fontSize: 12.5, color: T.ink3, flexWrap: "wrap" }}>
          {["选来源并上传", "对列确认", "看差异", "完成"].map((s, i) => (
            <span key={s} style={{ fontWeight: im.step === i + 1 ? 650 : 400, color: im.step === i + 1 ? T.acc : T.ink3 }}>{i + 1}. {t(s)}</span>
          ))}
          <span style={{ flex: 1 }} />
          {im.step < 4 && link("放弃这次导入", () => void doDiscard(), true)}
        </div>
        {im.step === 1 && (<>
          <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
            {PLATFORMS.map(([k, lb]) => (
              <button key={k} type="button" onClick={() => setImp({ ...im, platform: k })}
                style={{ height: 30, padding: "0 12px", borderRadius: 8, fontSize: 13, cursor: "pointer",
                  border: `1px solid ${im.platform === k ? "#6d28d9" : "#dcd8e6"}`, background: im.platform === k ? "#f1ecfd" : "transparent",
                  color: im.platform === k ? "#6d28d9" : T.ink2 }}>{t(lb)}</button>
            ))}
          </div>
          <div style={{ fontSize: 13, color: T.ink2 }}>{t("在哪导出：")}{t(PLATFORMS.find((p) => p[0] === im.platform)?.[2] || "")}</div>
          <div style={muted}>{t("我们不会连接这家的任何接口，只读你上传的这一份表格；手机号和邮箱一进来就加密打码，不保存明文。")}</div>
          <div style={muted}>{t("支持 .xlsx / .csv，最大 5MB、最多 5000 人；老版 .xls 请先另存为 .xlsx。")}</div>
          <input type="file" accept=".xlsx,.xlsm,.csv" disabled={busy} aria-label={t("选择要导入的表格")} onChange={(ev) => void doUpload(ev.target.files?.[0])} style={{ maxWidth: "100%" }} />
        </>)}
        {/* 组织导入也先查毒——显示「已查毒·安全」/「未启用查毒」（旧后端没有 scan 不显示） */}
        {(im.step === 2 || im.step === 3) && up?.scan ? <ScanLine items={[up.scan]} /> : null}
        {im.step === 2 && up && (<>
          <div style={muted}>{tf("第 {n} 行是表头，共 {d} 人。请确认每个字段对应哪一列（姓名必选，另外至少选一个能认人的列）。", { n: up.header_row, d: up.rows })}</div>
          {(up.warnings || []).includes("macro") && <div style={{ ...muted, color: "#b45309" }}>{t("文件里带宏，已忽略（不会执行）")}</div>}
          {FIELDS.map(([f, lb]) => (
            <label key={f} style={{ display: "flex", alignItems: "center", gap: 10, rowGap: 4, fontSize: 13, flexWrap: "wrap", minWidth: 0 }}>
              <span style={{ flex: "0 1 200px", minWidth: 0, color: T.ink2 }}>{t(lb)}{f === "name" ? " *" : ""}</span>
              <select value={im.cmap[f] || ""} style={{ ...sel, minWidth: 0 }} onChange={(ev) => { const c = { ...im.cmap }; if (ev.target.value) c[f] = ev.target.value; else delete c[f]; setImp({ ...im, cmap: c }); }}>
                <option value="">{t("不用")}</option>
                {(up.columns || []).map((c: string) => <option key={c} value={c}>{c}</option>)}
              </select>
            </label>
          ))}
          <div style={{ overflowX: "auto" }}>
            <table style={{ borderCollapse: "collapse", fontSize: 12.5 }}>
              <thead><tr>{(up.columns || []).map((c: string) => <th key={c} style={{ textAlign: "left", padding: "4px 8px", borderBottom: T.rowLine, whiteSpace: "nowrap" }}>{c}</th>)}</tr></thead>
              <tbody>{(up.sample || []).map((r: any, i: number) => (
                <tr key={i}>{(up.columns || []).map((c: string) => <td key={c} style={{ padding: "4px 8px", whiteSpace: "nowrap", color: T.ink2 }}>{r[c]}</td>)}</tr>
              ))}</tbody>
            </table>
          </div>
          <div><Btn2 primary onClick={() => doMap()}>{t("下一步：看差异")}</Btn2></div>
        </>)}
        {im.step === 3 && plan && (<>
          <div style={{ fontSize: 13, color: T.ink2 }}>
            {tf("新增 {n} · 离开 {d} · 换上级 {x} · 换部门 {y} · 职务变化 {z} · 无变化 {u}", {
              n: plan.summary.new, d: plan.summary.leave, x: plan.summary.manager, y: plan.summary.dept, z: plan.summary.title, u: plan.summary.unchanged })}
          </div>
          {/* 管理员导入（A）：范围外的变化只给人数，不出名字；提交照旧整批拒 */}
          {(plan.out_of_scope?.people > 0 || plan.out_of_scope?.departments > 0) && (
            <div style={{ fontSize: 12.5, color: "#b45309", display: "grid", gap: 2 }}>
              {plan.out_of_scope.people > 0 && <span>{tf("另有 {n} 人不在你的管理范围", { n: plan.out_of_scope.people })}</span>}
              {plan.out_of_scope.departments > 0 && <span>{tf("另有 {n} 个部门不在你的管理范围", { n: plan.out_of_scope.departments })}</span>}
            </div>
          )}
          <div style={{ display: "flex", gap: 16, flexWrap: "wrap", fontSize: 12.5, color: T.ink2 }}>
            {plan.options?.root_candidate && (
              <label style={{ display: "inline-flex", gap: 6, alignItems: "center" }}>
                <input type="checkbox" checked={!!plan.options.strip_root} onChange={(ev) => void doMap({ strip_root: ev.target.checked })} />
                {tf("部门第一段「{x}」是公司名，去掉", { x: plan.options.root_candidate })}
              </label>
            )}
            {im.cmap.dept_head && (
              <label style={{ display: "inline-flex", gap: 6, alignItems: "center" }}>
                <input type="checkbox" checked={!!plan.options?.infer_from_dept_head} onChange={(ev) => void doMap({ infer_from_dept_head: ev.target.checked })} />
                {t("没写直属上级的人，上级 = 所在部门的主管")}
              </label>
            )}
            {(plan.options?.status_values || []).map((s: any) => (
              <label key={s.value} style={{ display: "inline-flex", gap: 6, alignItems: "center" }}>
                <input type="checkbox" checked={!!s.left} onChange={() => {
                  const cur = new Set<string>((plan.options.status_values || []).filter((x: any) => x.left).map((x: any) => x.value));
                  if (cur.has(s.value)) cur.delete(s.value); else cur.add(s.value);
                  void doMap({ left_values: [...cur] });
                }} />
                {tf("状态「{x}」算离开（{n} 人）", { x: s.value, n: s.count })}
              </label>
            ))}
          </div>
          {plan.conflicts.length > 0 && (
            <div style={{ padding: "8px 0", borderTop: T.rowLine }}>
              <div style={{ fontSize: 13.5, fontWeight: 600, paddingBottom: 4, color: plan.summary.unresolved ? "#c2410c" : undefined }}>
                {t("需处理")} <span style={{ ...muted, fontWeight: 400 }}>{plan.summary.unresolved ? tf("还有 {n} 条没处理，处理完才能确认", { n: plan.summary.unresolved }) : t("都处理好了")}</span>
              </div>
              {plan.conflicts.map((c: any) => (
                <div key={c.id} style={{ display: "flex", alignItems: "center", gap: 8, padding: "5px 0", fontSize: 13, flexWrap: "wrap" }}>
                  <span style={{ flex: "1 1 260px", minWidth: 0 }}>
                    <b style={{ fontWeight: 600 }}>{c.name}</b>{" "}<span style={{ color: T.ink2 }}>{t(CONF_CN[c.kind] || c.kind)}</span>
                    {c.value && <span style={muted}>{" "}「{c.value}」</span>}
                  </span>
                  {c.auto ? <span style={muted}>{t("已自动处理")}</span> : (
                    <select value={c.choice || ""} style={sel} onChange={(ev) => void doResolve(c.id, ev.target.value)}>
                      <option value="">{t("请选择…")}</option>
                      {c.options.filter((o: any) => !String(o.choice).startsWith("row:") || !ANY_ROW.has(c.kind)).map((o: any) => (
                        <option key={o.choice} value={o.choice}>{td(o.label)}</option>
                      ))}
                      {ANY_ROW.has(c.kind) && (plan.rows_index || []).filter((r: any) => r[0] !== c.row).map((r: any) => (
                        <option key={r[0]} value={`row:${r[0]}`}>{r[1]}{r[2] ? ` · ${r[2]}` : ""}</option>
                      ))}
                    </select>
                  )}
                </div>
              ))}
            </div>
          )}
          {group("new", "新增成员", plan.groups.new, (x) => checkRow(x.id,
            <span>{x.kind === "back" ? `${t("重新加入")} · ` : x.kind === "link" ? `${t("对上账号")} · ` : ""}<b style={{ fontWeight: 600 }}>{x.name}</b>
              {x.dept ? <span style={muted}> · {x.dept}</span> : null}{x.manager ? <span style={muted}> · {tf("上级：{x}", { x: x.manager })}{x.inferred ? t("（按部门主管推出）") : ""}</span> : null}
              {x.title ? <span style={muted}> · {x.title}</span> : null}</span>, acctTag(x)))}
          {group("suggest", "可能对得上账号", plan.groups.suggest || [], (x) => (
            <div key={x.id} style={{ display: "flex", alignItems: "center", gap: 8, padding: "5px 0", fontSize: 13 }}>
              <b style={{ fontWeight: 600 }}>{x.name}</b>{acctTag(x)}
            </div>
          ))}
          {group("leave", "离开", plan.groups.leave, (x) => checkRow(x.id,
            <span><b style={{ fontWeight: 600 }}>{x.name}</b> <span style={muted}>{x.reason === "status" ? t("表格里状态是离开") : t("表格里没有这个人")}</span>
              {x.reports ? <span style={{ ...muted, color: "#b45309" }}> · {tf("有 {n} 位下属，暂由更上一级接手", { n: x.reports })}</span> : null}</span>,
            x.user_id && isBoss ? (   /* 「一并停用」只老板能带（后端管理员带了整批 403） */
              <label style={{ display: "inline-flex", gap: 4, alignItems: "center", fontSize: 12, color: T.ink3 }}>
                <input type="checkbox" checked={im.disable.has(Number(x.user_id))} disabled={im.excluded.has(x.id)} onChange={() => toggleDisable(Number(x.user_id))} />
                {t("一并停用 Lucia 账号")}
              </label>) : null))}
          {group("manager", "换上级", plan.groups.manager, (x) => checkRow(x.id,
            <span><b style={{ fontWeight: 600 }}>{x.name}</b> <span style={muted}>{arrow(x.from, x.to)}{x.dotted ? ` · ${tf("第二上级：{x}", { x: x.dotted })}` : ""}</span></span>))}
          {group("dept", "换部门", plan.groups.dept, (x) => checkRow(x.id,
            <span><b style={{ fontWeight: 600 }}>{x.name}</b> <span style={muted}>{arrow(x.from, x.to)}</span></span>))}
          {group("title", "职务变化", plan.groups.title, (x) => checkRow(x.id,
            <span><b style={{ fontWeight: 600 }}>{x.name}</b> <span style={muted}>{arrow(x.from, x.to)}</span></span>))}
          {group("departments", "部门变化", plan.groups.departments, (x) => checkRow(x.id,
            <span>{x.kind === "new" ? tf("新增部门「{x}」", { x: x.path }) : x.kind === "rename" ? tf("部门改名：{x}", { x: arrow(x.from, x.to) })
              : tf("撤销部门「{x}」", { x: x.path })}
              {x.kind === "archive" && (x.members_inside || []).length > 0 && <span style={{ ...muted, color: "#b45309" }}> · {tf("里面还有：{x}", { x: x.members_inside.join("、") })}</span>}</span>))}
          <div style={{ padding: "10px 12px", borderRadius: 10, background: dark ? "rgba(255,255,255,.04)" : "#f7f6fa", fontSize: 12.5, color: T.ink2, display: "grid", gap: 4 }}>
            <b style={{ fontWeight: 600 }}>{t("生效后会发生什么")}</b>
            {plan.effects.placeholders > 0 && <span>{tf("会新建 {n} 个占位成员（还没开账号，不能登录）", { n: plan.effects.placeholders })}</span>}
            {plan.effects.linked > 0 && <span>{tf("{n} 人对上了 Lucia 账号", { n: plan.effects.linked })}</span>}
            {(plan.effects.leaving_with_reports || []).length > 0 && <span>{tf("这些人离开后，他们的下属暂由更上一级接手：{x}", { x: plan.effects.leaving_with_reports.join("、") })}</span>}
            {/* 原来写「审批、权限不受影响」—— 起审批按上下级走，与实际相反 */}
            <span>{t("审批单会按新的上下级走：在途的单当场重新分派；换了上级、换了部门或离开的人，旧上级给他开的能力、额度、代批和临时破例会当场收回。")}</span>
            <span>{t("角色、老板直接设的能力与额度不变；AI 同事能做什么仍按这些设置。")}</span>
            <span>{t(im.disable.size
              ? "只停用你勾了「一并停用 Lucia 账号」的人；不新建账号，也不改任何人的角色。"
              : "不会新建或停用任何 Lucia 账号，也不会改任何人的角色。")}</span>
            <span>{t(isBoss ? "7 天内、之后没有新改动时可以一键撤销（撤销不会恢复已停用的账号）。" : "生效后如需撤销，请找老板操作（7 天内、之后没有新改动时可以一键撤销）。")}</span>
          </div>
          <div style={{ display: "flex", gap: 10, flexWrap: "wrap" }}>
            <Btn2 primary onClick={doApply}>{t("确认生效")}</Btn2>
            <Btn2 onClick={() => setImp({ ...im, step: 2 })}>{t("改列对应")}</Btn2>
            <Btn2 onClick={() => api.orgImportDiffCsv(im.batch as number).catch(() => ping(t("导出失败，请重试")))}>{t("导出差异 CSV")}</Btn2>
          </div>
        </>)}
        {im.step === 4 && im.result && (<>
          <div style={{ fontSize: 13.5 }}>{tf("已生效：新建 {n} 人、{d} 个部门，更新 {x} 处。", { n: im.result.applied?.new_people || 0, d: im.result.applied?.new_depts || 0, x: im.result.applied?.updated || 0 })}</div>
          {(im.result.disabled || []).length > 0 && <div style={muted}>{tf("已停用 {n} 个账号", { n: im.result.disabled.length })}</div>}
          {effectsText(im.result.effects).map((x) => <div key={x} style={muted}>{x}</div>)}
          {im.result.effects && !effectsText(im.result.effects).length && <div style={muted}>{t("没有需要重新分派的审批单，也没有要收回的设置")}</div>}
          {im.result.warning && <div style={{ ...muted, color: "#c2410c" }}>{td(im.result.warning)}</div>}
          <div style={{ display: "flex", gap: 10, flexWrap: "wrap" }}>
            <Btn2 primary onClick={() => setImp(null)}>{t("回到组织架构")}</Btn2>
            {isBoss && <Btn2 onClick={() => doUndo(im.batch as number)}>{t("撤销本次导入")}</Btn2>}
          </div>
        </>)}
      </div>
    );
  };

  const roots = kids.get(null) || [];
  const loose = membersOf(null);
  const recent = batches.filter((b) => b.status !== "preview").slice(0, 5);
  // 变更记录（只老板·GET /org/changes·近 30 天）：「管理员与一键收回」里写的「组织架构 → 变更记录可查」就是这里
  const loadChanges = () => {
    setChanges(null);
    api.orgChanges(30).then((r: any) => setChanges(Array.isArray(r?.items) ? r.items : []))
      .catch((e: any) => setChanges([{ __err: e?.status === 404 ? "old" : loadErrMsg(e) || "err" }]));
  };
  const toggleChanges = () => { if (showChanges) setShowChanges(false); else { setShowChanges(true); loadChanges(); } };
  const changesBlock = () => {
    const err = changes?.[0]?.__err;
    return (
      <div data-org-changes style={{ borderTop: T.rowLine, padding: "6px 4px 8px" }}>
        <div style={{ fontSize: 13.5, fontWeight: 600, padding: "4px 0" }}>{t("变更记录")} <span style={{ ...muted, fontWeight: 400 }}>{t("近 30 天")}</span></div>
        {changes == null ? <div style={muted}>{t("正在载入…")}</div>
          : err === "old" ? <div style={{ ...muted, color: "#b45309" }}>{t("需要升级服务端后才能查看变更记录")}</div>
          : err ? <LoadFail msg={err === "err" ? "" : err} onRetry={loadChanges} />
          : !changes.length ? <div style={muted}>{t("近 30 天没有组织与权限的变动")}</div>
          : changes.slice(0, 100).map((c, i) => (
            <div key={i} style={{ display: "flex", gap: 10, padding: "3px 0", fontSize: 13, flexWrap: "wrap" }}>
              <span style={muted}>{String(c.ts || "").slice(0, 16).replace("T", " ")}</span>
              <span>{t(changeLabel(String(c.event || "")))}</span>
              {c.by && <span style={muted}>{td(String(c.by))}</span>}
              {c.detail?.ticket != null && <span style={muted}>#{c.detail.ticket}</span>}
            </div>
          ))}
      </div>
    );
  };
  return (
    <Section title={t("组织架构")} extra={!demo && !outdated && tree && !imp ? (<>
      {isBoss && <Btn2 onClick={() => setNewDept({ parent: null, name: "" })}>{t("新建部门")}</Btn2>}
      {canImport && <Btn2 primary onClick={startImport}>{t("导入表格")}</Btn2>}
    </>) : null}>
      {demo ? <div style={{ fontSize: 13.5, color: T.ink3, padding: "8px 4px" }}>{t("演示模式 · 登录后可用")}</div>
        : outdated ? <div style={{ fontSize: 13.5, color: "#b45309", padding: "8px 4px" }}>{t("需要升级服务端后才能使用组织架构")}</div>
        : fail !== null ? <LoadFail msg={fail} onRetry={load} />
        : !tree ? <div style={{ fontSize: 13.5, color: T.ink3, padding: "8px 4px" }}>{t("正在载入…")}</div>
        : imp ? wizard(imp) : (<>
          <div style={{ ...muted, padding: "0 4px 8px" }}>
            {t("多级部门 + 每人一个直属上级。设了上级后，审批单先到直属上级、逐级往上送，到额度够的那一级（或老板）终审；上级在「我的团队」只看下属的工作记录，看不到聊天原文。权限与 AI 同事能做什么不受影响。")}
            {tree.enabled === false && <span style={{ color: "#b45309" }}>{" "}{t("（运维总闸关着：组织数据照常保存）")}</span>}
          </div>
          {tree.stats && <div style={{ ...muted, padding: "0 4px 6px" }}>{tf("{n} 人 · {d} 个部门 · {x} 个占位", { n: tree.stats.people, d: tree.stats.departments, x: tree.stats.placeholders })}
            {" · "}{link(showLeft ? "隐藏已离开" : "显示已离开", () => setShowLeft(!showLeft))}
            {isBoss && <>{" · "}{link(showChanges ? "收起变更记录" : "变更记录", toggleChanges)}</>}</div>}
          {tree.is_admin && !isBoss && <div style={{ ...muted, padding: "0 4px 6px", color: "#6d28d9" }}>{t(canEdit
            ? "你是管理员：这里只显示老板划给你的部门；不能改自己和老板，也不能把人挪出你的范围。"
            : "你是管理员：这里只显示老板划给你的部门。老板没给你「编辑组织架构」，这里只能查看。")}</div>}
          {isBoss && showChanges && changesBlock()}
          {isBoss && settingsBlock()}
          {newDept && newDept.parent === null && newDeptForm()}
          {roots.map((d) => deptNode(d, 0))}
          {loose.length > 0 && (
            <div style={{ borderTop: T.rowLine, paddingTop: 6 }}>
              <div style={{ fontSize: 13.5, fontWeight: 600, padding: "4px 0" }}>{t("不在任何部门")}</div>
              {loose.map(personRow)}
            </div>
          )}
          {(tree.unassigned || []).length > 0 && (
            <div style={{ borderTop: T.rowLine, paddingTop: 6 }}>
              <div style={{ fontSize: 13.5, fontWeight: 600, padding: "4px 0" }}>{t("还没加进组织的员工")}</div>
              {(tree.unassigned || []).map((u) => (
                <div key={u.user_id}>
                  <div style={{ display: "flex", alignItems: "center", gap: 8, padding: "5px 0 5px 4px", fontSize: 13.5, flexWrap: "wrap" }}>
                    <span>{u.name || t("（未命名）")}</span>
                    {u.account_disabled && <span style={{ ...muted, color: "#c2410c" }}>{t("账号已停用")}</span>}
                    <span style={{ flex: 1 }} />
                    {canEdit && link("加进组织", () => setEdit({ user_id: u.user_id, name: u.name, dept_id: null, manager_person_id: null, dotted_person_id: null, title: "", status: "active", is_boss: u.is_boss }))}
                  </div>
                  {edit && !edit.person_id && edit.user_id === u.user_id && editor(edit)}
                </div>
              ))}
            </div>
          )}
          {!roots.length && !loose.length && !(tree.unassigned || []).length && <div style={{ ...muted, padding: "8px 4px" }}>{t("还没有组织架构：可以新建部门，或导入管理后台导出的表格")}</div>}
          {recent.length > 0 && (
            <div style={{ borderTop: T.rowLine, paddingTop: 6, marginTop: 6 }}>
              <div style={{ fontSize: 13.5, fontWeight: 600, padding: "4px 0" }}>{t("最近导入")}</div>
              {recent.map((b) => (
                <div key={b.batch_id} style={{ display: "flex", alignItems: "center", gap: 10, padding: "4px 0", fontSize: 13, flexWrap: "wrap" }}>
                  <span style={muted}>{String(b.applied_at || b.created_at || "").slice(0, 16).replace("T", " ")}</span>
                  <span>{t(PLATFORMS.find((p) => p[0] === b.platform)?.[1] || b.platform)}</span>
                  <span style={muted}>{t(STATUS_CN[b.status] || b.status)}</span>
                  <span style={{ flex: 1 }} />
                  {b.can_undo && link("撤销这次导入", () => void doUndo(b.batch_id), true)}
                </div>
              ))}
            </div>
          )}
        </>)}
    </Section>
  );
}
