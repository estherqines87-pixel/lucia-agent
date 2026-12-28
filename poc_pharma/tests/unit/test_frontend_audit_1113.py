"""管理员范围是子部门时组织树空白（前端父部门不在返回里也当根 + 后端管理员分支把范围外父部门置空）；桌面端部门改名 / 移动
用 window.prompt（Electron 没有）→ 应用内输入与部门下拉；新组件里不再有原生 prompt / confirm / alert；管理员保存某人只
发改过的项 / 只看到用得了的按钮 / 读不到如实说 + 重试 / 导入确认页按实际行为写并列出 effects / 变更记录入口 /安全值守
页读不到不显示「一切正常」/ 回车排除输入法 / 删习惯先确认 / 反馈防连点 / 段落背景读不到不显示状态 / 同事性格读库失败如
实说 /手机宽度不溢出 / 可访问性；海外通道员工话术三语、「试用」改「暂定」、再验身取消不报错、422 人话、导入上传分型、
保留天数后端下发。"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[3]
SRC = ROOT / "frontend" / "src"
NEW = ("OrgPanel.tsx", "CapabilityPanel.tsx", "QuotaPanel.tsx", "DelegationPanel.tsx", "AdminPanel.tsx", "ApprovalBoxes.tsx",
       "TeamPage.tsx", "ArgusPage.tsx", "ComputeRuns.tsx", "ColleagueHabits.tsx", "UploadVault.tsx", "OutputFile.tsx",
       "KbContextNote.tsx", "panelState.tsx", "AiNote.tsx", "AiHelp.tsx", "StepTrail.tsx", "reauth.tsx")


def _r(name: str) -> str:
    return (SRC / name).read_text(encoding="utf-8")


def _code(name: str) -> str:
    """去掉 // 整行注释（注释里可以提 window.prompt 的历史）。"""
    return "\n".join(ln for ln in _r(name).splitlines() if not ln.strip().startswith("//"))


# ── 原生弹框：桌面端 Electron 没有 window.prompt；原生 confirm 是带「frontend」标题的丑窗 ─────────────────
def test_新组件里没有原生prompt_confirm_alert() -> None:
    for f in NEW:
        s = _code(f)
        for bad in ("window.prompt(", "window.confirm(", "window.alert("):
            assert bad not in s, (f, bad)
        assert not re.search(r"(?<![\w.])(prompt|confirm|alert)\(", s), f
    org = _code("OrgPanel.tsx")
    assert org.count("await uiConfirm(") >= 3 and 'import { uiConfirm } from "./confirm";' in org
    # 改名 = 应用内输入框；移动 = 部门下拉（管理员没有「最上一层」）
    assert 'mode: "rename"' in org and 'mode: "move"' in org and "moveTargets(d).map(" in org
    assert '{isBoss ? <option value="top">{t("最上一层")}</option> : <option value="" disabled>{t("选一个上级部门")}</option>}' in org


# ── 管理员范围是子部门：父部门不在返回里 → 当根（前端）+ 后端管理员分支置空 ─────────────────────────────
def test_组织树_父部门不在返回里也当根() -> None:
    org = _code("OrgPanel.tsx")
    assert "const ids = new Set(depts.map((d) => d.dept_id));" in org
    assert "d.parent_id != null && ids.has(d.parent_id) ? d.parent_id : null" in org


async def test_后端_管理员分支_范围外父部门置空(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma import org_api
    snap = {
        "depts": {1: {"name": "公司", "parent_id": None, "archived_at": None, "sort_no": 0},
                  2: {"name": "销售部", "parent_id": 1, "archived_at": None, "sort_no": 0},
                  3: {"name": "华东组", "parent_id": 2, "archived_at": None, "sort_no": 0}},
        "people": {10: {"user_id": 5, "dept_id": 3, "status": "active", "manager_person_id": 11, "title": ""},
                   11: {"user_id": 6, "dept_id": 1, "status": "active", "manager_person_id": None, "title": ""}},
        "uid_pid": {5: 10, 6: 11}, "user_names": {5: "王芳", 6: "陈立", 7: "管理员"}, "boss_uids": {1},
        "disabled_uids": set(), "settings": {},
    }

    async def _snap(_eid: int) -> dict[str, Any]:
        return snap

    async def _adm(_user: dict[str, Any]) -> dict[str, Any]:
        return {"scope": {"dept_ids": [2], "can_edit_org": True, "can_import": False}}

    monkeypatch.setattr(org_api, "_snap", _snap)
    monkeypatch.setattr(org_api, "_admin_of", _adm)
    out = await org_api.org_tree({"role": "manager", "enterprise_id": 1, "user_id": 7})
    ds = {d["dept_id"]: d for d in out["departments"]}
    assert set(ds) == {2, 3}                                   # 范围 = 销售部 + 子部门
    assert ds[2]["parent_id"] is None and ds[3]["parent_id"] == 2   # 父部门「公司」在范围外 → 销售部当根；范围内的父子关系不动
    assert [p["person_id"] for p in out["people"]] == [10]
    # 老板分支照旧回真实父部门
    out_b = await org_api.org_tree({"role": "boss", "enterprise_id": 1, "user_id": 1})
    assert {d["dept_id"]: d["parent_id"] for d in out_b["departments"]} == {1: None, 2: 1, 3: 2}


# ── 管理员：保存只发改过的项 / 只看到用得了的按钮 ───────────────────────────────────────────────────
def test_管理员_保存只发改过的项_范围外现值灰掉() -> None:
    org = _code("OrgPanel.tsx")
    i = org.index("const saveEdit = async () => {")
    body = org[i:i + 1200]
    assert "if (!edit.orig || edit[k] !== edit.orig[k]) body[k] = edit[k];" in body
    assert "if (Object.keys(body).length === 1) { setEdit(null); return; }" in body
    assert "body.manager_person_id = edit.manager_person_id" not in org          # 原来整份都发 → 管理员 403
    assert "const keepOpt = (id: number | null, inList: boolean, label: string) =>" in org
    assert "<option value={id} disabled>{label}</option>" in org
    assert org.count("keepOpt(e.") == 3                                         # 部门 / 主上级 / 第二上级


def test_管理员_只看到用得了的按钮() -> None:
    org = _code("OrgPanel.tsx")
    assert "const canEdit = isBoss || !!tree?.admin_scope?.can_edit_org;" in org
    assert "const editable = (p: Person) => canEdit && (isBoss || (!p.is_boss && p.person_id !== tree?.me));" in org
    assert "{isOpen && canEdit && (<>" in org                                  # 部门四个操作
    assert "x.user_id && isBoss ? (" in org                                     # 「一并停用」只老板
    assert '{isBoss && <Btn2 onClick={() => doUndo(im.batch as number)}>{t("撤销本次导入")}</Btn2>}' in org
    assert '{canEdit && link("加进组织"' in org
    assert "onClick={can ? toggleEdit : undefined}" in org


# ── 读不到如实说 + 重试（原来一直「正在载入…」或当成「没有数据」）──────────────────────────────────────
def test_各面板读不到有单独状态和重试() -> None:
    ps = _r("panelState.tsx")
    assert "export function LoadFail(" in ps and "export function loadErrMsg(" in ps and 't("重试")' in ps
    for f in ("OrgPanel.tsx", "CapabilityPanel.tsx", "QuotaPanel.tsx", "DelegationPanel.tsx", "AdminPanel.tsx",
              "ApprovalBoxes.tsx", "TeamPage.tsx", "ArgusPage.tsx", "ComputeRuns.tsx", "ColleagueHabits.tsx"):
        s = _code(f)
        assert 'from "./panelState"' in s and "<LoadFail " in s, f
    cap = _code("CapabilityPanel.tsx")
    assert "if (e?.status === 404) setOutdated(true); else setFail(loadErrMsg(e));" in cap
    assert cap.count('t("需要升级服务端后才能设置能力权限")') == 2               # 老板页与下发页都认旧后端
    for f in ("ApprovalBoxes.tsx", "TeamPage.tsx"):
        assert "else setFail(loadErrMsg(e));" in _code(f), f                     # 404 以外的失败不再当「暂无」


def test_再验身取消不报错_409和404重新加载() -> None:
    box = _code("ApprovalBoxes.tsx")
    i = box.index("const act = async (it: any")
    seg = box[i:i + 1800]
    assert "if (e?.cancelled) return;" in seg and "e?.status === 409 || e?.status === 404" in seg
    cap = _code("CapabilityPanel.tsx")
    assert "if (e?.cancelled) return;" in cap and "if (e?.status === 409 || e?.status === 404) load();" in cap


# ── 导入确认页文案与实际一致 + 生效后列出 effects；变更记录入口 ──────────────────────────────────────────
def test_导入确认页按实际行为写_生效后列出effects() -> None:
    org = _code("OrgPanel.tsx")
    assert "组织架构目前只用于查看和整理；审批、权限与 AI 同事能做什么都不受影响。" not in org   # 起与实际相反
    assert "审批单会按新的上下级走：在途的单当场重新分派" in org
    assert "const effectsText = (eff: any): string[] =>" in org
    assert 'tf("在途审批单重新分派 {n} 张", { n })' in org
    assert "effectsText(im.result.effects).map(" in org and "effectsText(r?.effects)" in org
    assert 'tf("已保存 · 在途审批单重新分派 {n} 张", { n })' in org            # 改某人后改派了几张也说


def test_变更记录有入口() -> None:
    org = _code("OrgPanel.tsx")
    assert "api.orgChanges(30)" in org and 'link(showChanges ? "收起变更记录" : "变更记录", toggleChanges)' in org
    assert "const changeLabel = (ev: string) =>" in org
    api = _r("api.ts")
    assert "orgChanges: (days = 30) => req(`/api/dashboard/org/changes?days=${Number(days)}`)," in api
    adm = _code("AdminPanel.tsx")
    assert "可在上面「组织架构」里点「变更记录」查看" in adm


# ── 安全值守页 ─────────────────────────────────────────────────────────────────────────────────
def test_安全值守_读不到不显示一切正常() -> None:
    a = _code("ArgusPage.tsx")
    assert "24 小时巡查中" not in a                                           # 常亮的「巡查中」去掉
    assert 'useState<"loading" | "ok" | "old" | "err">' in a and 'api.backendAtLeast("1.3.73")' in a
    assert "{!ovOk ? ovNote : <div" in a                                       # 各类状况：没读到不画「正常」格子
    i = a.index('title={t("还没处理的问题")}')
    assert "!ovOk ?" in a[i:i + 400]                                           # 没读到不说「目前没有需要处理的问题」
    assert "e?.status === 409 || e?.status === 410" in a and "dropCard(c.id)" in a
    assert '(e.nativeEvent as any).isComposing && (e.nativeEvent as any).keyCode !== 229' in a
    assert 'aria-label={t("问 Argus 一个安全或隐私问题")}' in a
    comp = _code("ComputeRuns.tsx")
    assert '"loading"' in comp and "<QsSkelRow " in comp and 't("需要升级服务端后才能查看计算记录")' in comp


# ── 个人资料 / 反馈 / 段落背景 / 同事性格 ──────────────────────────────────────────────────────────
def test_删习惯先确认_反馈防连点_段落背景读不到不显示状态() -> None:
    prof = _code("ProfilePage.tsx")
    i = prof.index("const drop = async (h: Habit) => {")
    seg = prof[i:i + 600]
    assert seg.index("await uiConfirm(") < seg.index("profileApi.myHabitDelete(")
    assert "if (r?.error) { setErr(td(String(r.error))); return; }" in prof
    app = _code("LiquidApp.tsx")
    assert "const fbBusy = useRef(false);" in app and "if (fbBusy.current) return;" in app
    sp = _code("SettingsPanel.tsx")
    assert "if (fbBusy) return;" in sp and "setFbBusy(true);" in sp
    assert "秘书Sue" not in sp and "秘书 Esther 会出来引导" in sp
    kb = _code("KbContextNote.tsx")
    assert "else setOn(true)" not in kb and "if (alive) setOn(true)" not in kb  # 读不到不再一律「已开」
    assert 'on === null ? t("开着时：' in kb


def test_同事性格_读库失败如实说_试用改暂定_告知卡窄屏在顶部() -> None:
    ch = _code("ColleagueHabits.tsx")
    assert "if (r?.error) { setData(null); setState(\"err\"); setErrMsg(String(r.error)); return; }" in ch
    assert 'trial: ["暂定", "y"]' in ch and 'tf("暂定 · 还剩 {n} 天确认"' in ch
    shown = re.findall(r'"([^"\n]*[一-鿿][^"\n]*)"', ch)
    assert not [s for s in shown if "试用" in s or "转正" in s], "界面上不能再出现「试用」「转正」（易与已取消的计费试用混淆）"
    assert 'window.matchMedia?.("(max-width: 640px)")' in ch and "{ left: 8, right: 8, top: 8 }" in ch
    import inspect

    from poc_pharma import colleague_habits_api
    src = inspect.getsource(colleague_habits_api.my_habits)
    assert 'out["error"] = err' in src                                          # 本人那页同口径


# ── 手机宽度 / 可访问性 ──────────────────────────────────────────────────────────────────────────
def test_手机宽度不溢出() -> None:
    css = _r("sysui.css")
    assert ".qs-ap-acts { display: flex; gap: 6px; flex-wrap: wrap; justify-content: flex-end; }" in css
    assert ".qs-one .qs-row-r:has(.qs-ap-acts) { flex: 1 1 100%; justify-content: flex-start; }" in css
    assert '<span className="qs-ap-acts"' in _code("ApprovalBoxes.tsx")
    org = _code("OrgPanel.tsx")
    assert 'const rowStyle = { display: "flex", alignItems: "center", gap: 10, fontSize: 13, flexWrap: "wrap", minWidth: 0 } as const;' in org
    assert '<span style={{ flex: "0 1 200px", minWidth: 0, color: T.ink2 }}>' in org     # 对列确认：原来固定 200px 撑出屏幕


def test_可访问性_按钮与名字() -> None:
    for f in ("OrgPanel.tsx", "DelegationPanel.tsx", "AdminPanel.tsx", "QuotaPanel.tsx"):
        s = _code(f)
        assert not re.search(r"<span [^>]*onClick", s), f                        # 能点的都是 button
    org = _code("OrgPanel.tsx")
    assert "aria-pressed={on}" in org and 'aria-label={t("新的部门名称")}' in org and "aria-expanded={isOpen}" in org
    assert "aria-pressed={on}" in _code("CapabilityPanel.tsx")
    assert 'aria-label={t("手动加一条")}' in _code("ColleagueHabits.tsx")
    assert 'aria-label={t("意见反馈")}' in _code("LiquidApp.tsx")
    for k in ('aria-label={t("委托人")}', 'aria-label={t("代批人")}', 'aria-label={t("开始时间")}', 'aria-label={t("结束时间")}'):
        assert k in _code("DelegationPanel.tsx"), k


# ── api 层：422 人话 / 导入上传分型 ───────────────────────────────────────────────────────────────
def test_api_422人话_导入上传402与2FA分型() -> None:
    api = _r("api.ts")
    assert 'return "提交的内容格式不对，请检查后再试";' in api
    i = api.index("orgImportUpload: (platform: string, file: File)")
    seg = api[i:i + 2600]
    assert "r.status === 402" in seg and "_onSuspended?.(" in seg and 'r.headers.get("X-QK-402")' in seg
    assert "e.twofaSetup = r.headers.get(\"X-QK-2FA-Setup\") === \"1\"" in seg and "_onTwofaSetup?.()" in seg
    assert "r.status === 423" in seg


_NODE = r"""
const mod = await import("%s");
const ok = mod.liteAtt({ name: "a.xlsx", ref: { id: "a".repeat(32), name: "a.xlsx", mime: "x", size: 3, days: 30 } });
const bad = mod.liteAtt({ name: "b.xlsx", ref: { id: "b".repeat(32), name: "b.xlsx", mime: "x", size: 3, days: "9999; drop" } });
const old = mod.liteAtt({ name: "c.xlsx", ref: { id: "c".repeat(32), name: "c.xlsx", mime: "x", size: 3 } });
console.log(JSON.stringify({ ok: ok.ref, bad: bad.ref, old: old.ref }));
"""


def test_保留天数_后端随引用下发_前端只收合法整数_node真跑(tmp_path: Path) -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("本机没有 node")
    js = tmp_path / "days.mjs"
    js.write_text(_NODE % (SRC / "chatAtts.ts").as_uri(), encoding="utf-8")
    run = subprocess.run([node, str(js)], capture_output=True, text=True, timeout=60)
    assert run.returncode == 0, run.stderr[-2000:]
    out = json.loads(run.stdout.strip().splitlines()[-1])
    assert out["ok"]["days"] == 30 and "days" not in out["bad"] and "days" not in out["old"]


# ── 海外通道员工话术三语 ───────────────────────────────────────────────────────────────────────
def test_海外通道员工话术三语_按这句话的语种() -> None:
    from poc_pharma.channels import router
    for k in ("fallback", "slow", "dm_ok", "dm_fail", "file"):
        assert set(router._STAFF_T[k]) == {"zh", "en", "ms"}, k
        for lang in ("en", "ms"):
            assert not re.search(r"[一-鿿]", router._STAFF_T[k][lang]), (k, lang)
    assert router._staff_text("slow", "") == router._STAFF_SLOW                  # 没有文字可判 → 中文（与原来一样）
    assert router._staff_text("slow", "帮我查下库存") == router._STAFF_SLOW
    assert router._staff_text("dm_ok", "send me the sales report") == router._STAFF_T["dm_ok"]["en"]
    assert router._staff_text("dm_fail", "saya mahu laporan jualan bulan ini") == router._STAFF_T["dm_fail"]["ms"]
    assert "{n}" in router._STAFF_T["file"]["en"] and "{n}" in router._STAFF_T["file"]["ms"]
    import inspect
    src = inspect.getsource(router)
    assert "return _STAFF_SLOW\n" not in src and "return _GROUP_DM_OK\n" not in src and "return _GROUP_DM_FAIL\n" not in src
    assert '_staff_text("fallback", text)' in src
