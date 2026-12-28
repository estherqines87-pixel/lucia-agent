"""（界面小项）的锁。

第 3 条：客户看得见的固定文字里不许出现「等法务 / 等律师看」这种内部待办记号（数据去向 / 体检报告 / 前端各页）。合规文
        档那一页（ComplianceDoc.tsx）是特意留着的例外——要不要一起拿掉等 ，名单写死在这里。
"""
from __future__ import annotations

import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
PKG = ROOT / "poc_pharma"
FE = ROOT / "frontend" / "src"

# ── 第 3 条：内部待办记号不进客户可见文字 ─────────────────────────────────────────────
_LEGAL_MARKS = ("待法务", "待律师")
# 客户看得见的后端固定文字所在的模块（Argus 整组 + 体检报告 + 个人信息请求）——只查字符串字面量，注释与文档串不算
_CUSTOMER_TEXT_MODULES = sorted(
    [*(PKG / "shared").glob("argus*.py"), *(PKG / "agents" / "argus").rglob("*.py"),
     PKG / "argus_api.py", PKG / "generators" / "pdf_argus_report.py", PKG / "shared" / "privacy_requests.py"])
# 例外：产品内「安全与合规说明」那一页的记号是特意标的（涉及承诺的句子如实标注）——拿不拿掉等
_LEGAL_MARK_EXEMPT_FE = {"ComplianceDoc.tsx"}


def _string_literals(path: Path) -> list[str]:
    """一个 .py 文件里除文档串以外的全部字符串字面量。"""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    doc_ids: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            body = getattr(node, "body", [])
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) \
                    and isinstance(body[0].value.value, str):
                doc_ids.add(id(body[0].value))
    return [n.value for n in ast.walk(tree)
            if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in doc_ids]


def _ts_code_only(text: str) -> str:
    """去掉 /* */ 与 // 注释后的前端源码（「://」不算注释开头）。"""
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    return "\n".join(re.split(r"(?<!:)//", ln, maxsplit=1)[0] for ln in text.splitlines())


def test_3_数据去向每一条说明都不带内部待办记号() -> None:
    from poc_pharma.shared import argus_egress as ae
    seen = 0
    for obj in (ae.PROTECTIONS, ae.DESTS, ae.NEVER_LEFT):
        blob = repr(obj)
        seen += len(blob)
        for w in _LEGAL_MARKS:
            assert w not in blob, f"数据去向的客户可见文字里出现了「{w}」"
    assert seen > 2000   # 确实读到了内容，不是空对象


def test_3_后端客户可见模块的字符串里没有内部待办记号() -> None:
    assert len(_CUSTOMER_TEXT_MODULES) >= 8
    bad = [(p.name, s[:40]) for p in _CUSTOMER_TEXT_MODULES for s in _string_literals(p)
           if any(w in s for w in _LEGAL_MARKS)]
    assert not bad, f"客户可见文字里出现了内部待办记号：{bad}"


def test_3_体检报告的存放说明不带记号_两种部署形态(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    from poc_pharma.generators import pdf_argus_report as rp
    from poc_pharma.shared import hosting
    for hosted in (True, False):
        monkeypatch.setattr(hosting, "is_hosted", lambda h=hosted: h)
        note = rp.storage_note()
        assert note.endswith("。") and not any(w in note for w in _LEGAL_MARKS)


# ── 第 8 条：话术「老板批准后」→「审批通过后」（审批人不一定是老板：上级 / 代批人也能批）──────────────
class _FakeKV:
    def __init__(self, data: dict[str, str]) -> None:
        self.data = data

    async def get(self, key: str):  # type: ignore[no-untyped-def]
        return self.data.get(key)

    async def delete(self, key: str) -> int:
        return 1 if self.data.pop(key, None) is not None else 0


async def test_8_重复提交已送审的价格导入_409话术写审批通过后(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    import pytest
    from fastapi import HTTPException

    from poc_pharma import price_api
    kv = _FakeKV({price_api._pv_key(3, "tok") + ":done": "审批单 #7"})

    async def fake_redis():  # type: ignore[no-untyped-def]
        return kv
    monkeypatch.setattr(price_api, "_redis", fake_redis)
    with pytest.raises(HTTPException) as ei:
        await price_api._take_preview(3, "tok")
    assert ei.value.status_code == 409
    assert ei.value.detail == "这批已经提交审批了（审批单 #7），审批通过后自动生效"
    # 已经直接生效过的那一种（批次号）一字不变
    kv.data[price_api._pv_key(3, "tok2") + ":done"] = "12"
    with pytest.raises(HTTPException) as ei2:
        await price_api._take_preview(3, "tok2")
    assert ei2.value.detail == "这批已经提交过了（批次 #12），不能重复提交"


def test_8_价格接口的报错文字不再写老板批准后_词典有新句型() -> None:
    assert not [s for s in _string_literals(PKG / "price_api.py") if "老板批准后" in s]
    for name in ("i18n_en.ts", "i18n_ms.ts"):
        assert '"这批已经提交审批了（审批单 #{n}），审批通过后自动生效":' in (FE / name).read_text(encoding="utf-8"), name


# ── 第 9 条：临时破例不印在给客户的单据上、不加在回复末尾（P11＝B）·内部留痕照留 ───────────────────
def _used_exception_turn(monkeypatch):  # type: ignore[no-untyped-def]
    """造一轮「真用到了破例」的状态（只动本上下文的 _CTX·不连库）。"""
    from datetime import UTC, datetime

    from poc_pharma.shared import org_grants as og
    from poc_pharma.shared import temp_exceptions as te
    row = {"exception_id": 12, "enterprise_id": 1, "kind": "quota", "key": "discount_pct", "value": 8,
           "granter_uid": 2, "grantee_uid": 3, "chat_id": "dash:1:3:c1",
           "expires_at": datetime(2026, 11, 20, 15, 59, tzinfo=UTC)}
    monkeypatch.setattr(og, "name_of", lambda uid: "陈立")
    logged: list[tuple[str, dict]] = []
    monkeypatch.setattr(og, "_log", lambda event, eid, **kw: logged.append((event, {"eid": eid, **kw})))
    tok = te._CTX.set({"text": "x", "uid": 3, "chat": "dash:1:3:c1", "used": [row]})
    return te, tok, logged


def test_9_用到破例的那一轮_只有内部说明与留痕_没有回复尾巴(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    te, tok, logged = _used_exception_turn(monkeypatch)
    try:
        note = te.turn_note()
        assert note.startswith("本单按临时口径（批准人 陈立 · 破例单 E-12")
        assert te.internal_note() == "内部记录（不要写进给客户的单据或文字）：" + note
        te.log_output("quotation", "报价单_示例_1.pdf")
        assert logged == [("exception_output", {"eid": 1, "exception_id": 12, "kind": "quota", "key": "discount_pct",
                                                 "grantee": 3, "output": "quotation", "ref": "报价单_示例_1.pdf"})]
    finally:
        te._CTX.reset(tok)
    assert te.turn_note() == "" and te.internal_note() == ""      # 没用到破例：什么都没有
    te.log_output("quotation", "x.pdf")
    assert len(logged) == 1
    assert not hasattr(te, "reply_tail")
    sb = (PKG / "shared" / "service_base.py").read_text(encoding="utf-8")
    assert "reply_tail" not in sb and "_prime_temp_policy(agent_name, request)" in sb   # 破例本身照常预取，只是不再加尾巴


def test_9_给同事的那一行状态不再承诺自动注明_并要求对客户文字里不提() -> None:
    from datetime import UTC, datetime, timedelta

    from poc_pharma.shared import temp_exceptions as te
    row = {"exception_id": 12, "kind": "quota", "key": "discount_pct", "value": 8, "granter_uid": 2,
           "expires_at": datetime.now(UTC) + timedelta(hours=3), "max_uses": None}
    blk = te.render([row], [])
    assert "本对话临时口径" in blk and "E-12" in blk
    assert "系统会自动注明" not in blk and "不会注明" in blk and "不要出现「临时口径」「破例」" in blk


def test_9_三种单据传了临时口径也不印(tmp_path) -> None:  # type: ignore[no-untyped-def]
    from docx import Document

    from poc_pharma.generators.contract_drafter import generate_contract_docx
    from poc_pharma.generators.pdf_pricelist import generate_price_list_pdf
    from poc_pharma.generators.pdf_quotation import generate_quotation_pdf
    from poc_pharma.shared import pdf_engine
    note = "本单按临时口径（批准人 陈立 · 破例单 E-12 · 有效至 11-07 23:59）"
    q = {"company_name": "示例公司", "customer_name": "示例客户", "customer_tier": "A", "valid_until": "2026-12-01",
         "sales_person": "李四", "items": [{"product_name": "A", "spec": "", "qty": 1, "unit_price": 10, "total": 10}],
         "total_amount": 10}
    with_note = generate_quotation_pdf({**q, "temp_note": note}, tmp_path / "q1.pdf")
    plain = generate_quotation_pdf(q, tmp_path / "q0.pdf")
    pl = generate_price_list_pdf({"company_name": "示例公司", "tier_label": "批发价", "generated_on": "2026-11-20",
                                  "items": [], "temp_note": note}, tmp_path / "p.pdf")
    if pdf_engine.available():
        t1, t0 = pdf_engine.text_layer(with_note.read_bytes()), pdf_engine.text_layer(plain.read_bytes())
        assert t1 == t0 and "示例客户" in t1                      # 带不带那一句，印出来的字一模一样
        for text in (t1, pdf_engine.text_layer(pl.read_bytes())):
            assert "临时口径" not in text and "破例" not in text
    c = generate_contract_docx({"contract_no": "C-1", "party_a": "示例客户", "party_b": "示例公司", "products": [],
                                "total_amount": 0, "validity_months": 12, "sales_person": "李四", "temp_note": note},
                               tmp_path / "c.docx")
    body = "\n".join(p.text for p in Document(str(c)).paragraphs)
    assert "示例客户" in body and "临时口径" not in body and "破例" not in body


def test_9_三个出单能力不把临时口径放进单据数据_只进内部说明与留痕() -> None:
    for rel, kind in (("quotation_gen.py", "quotation"), ("contract_gen.py", "contract"), ("price_list_gen.py", "price_list")):
        src = (PKG / "agents" / "sales" / "capabilities" / rel).read_text(encoding="utf-8")
        assert '["temp_note"]' not in src, rel
        assert 'result["internal_note"] = _tex.internal_note()' in src, rel
        assert f'_tex.log_output("{kind}", output_path.name)' in src, rel
    for rel in ("pdf_quotation.py", "pdf_pricelist.py", "contract_drafter.py"):
        assert not [s for s in _string_literals(PKG / "generators" / rel) if "temp_note" in s], rel


# ── 第 6 条：审批记录如实显示「已批准 · 还要再批一次」（后端 outcome=again）·两壳同一判定 ─────────────────
def test_6_后端每一种续办结果前端都有对应文字_again写还要再批一次() -> None:
    from poc_pharma.shared import approval_gate as ag
    src = (FE / "ApprovalSheets.tsx").read_text(encoding="utf-8")
    table = src[src.index("export const OUTCOME"):src.index("export function againRows")]
    for state in ag.RESUME_STATES:
        assert re.search(rf"\b{state}: \[", table), f"前端没登记续办结果 {state}（会退回只显示「已批准」）"
    assert 'again: ["已批准 · 还要再批一次", "acc"]' in table
    # 后端确实会给出这个结果：已核销 / 已批准的单续办状态是 again → outcome 就是 again
    for st in ("CONSUMED", "APPROVED"):
        assert ag.outcome_of({"status": st, "agent": "sales", "decided_at": None}, {"resume_state": "again"}) == "again"
    for name in ("i18n_en.ts", "i18n_ms.ts"):
        assert '"已批准 · 还要再批一次":' in (FE / name).read_text(encoding="utf-8"), name


def test_6_两壳老面板都留一行还要再批一次_同一个判定函数() -> None:
    blocks = []
    for name in ("ModuleDetail.tsx", "LiquidModules.tsx"):
        src = (FE / name).read_text(encoding="utf-8")
        assert 'import { againRows, statusLabel } from "./ApprovalSheets";' in src, name
        i = src.index("{againRows(approvals?.items).map(")
        blk = src[i:src.index("))}", i)]
        assert "t(statusLabel(a)[0])" in blk and "td(a.task)" in blk, name
        blocks.append(blk)
    assert blocks[0] == blocks[1], "两壳这一段必须一比一（改 ModuleDetail 再同步 LiquidModules）"
    sheets = (FE / "ApprovalSheets.tsx").read_text(encoding="utf-8")
    fn = sheets[sheets.index("export function againRows"):]
    fn = fn[:fn.index("\n}\n")]
    assert '=== "again"' in fn and '"APPROVED"' in fn and '"CONSUMED"' in fn and "48 * 3600 * 1000" in fn


# ── 第 7 条：凭证草稿侧栏按能力「凭证起草」出现（老板开给谁谁就有·也能把经理的关掉）────────────────────
EID7 = 77


def _caps_world(monkeypatch, policy: dict, rbac_on: bool = True) -> None:  # type: ignore[no-untyped-def]
    from poc_pharma.shared import capability_policy as cp
    monkeypatch.setitem(cp._CACHE, EID7, policy)
    monkeypatch.setattr("poc_pharma.shared.rbac._enabled", lambda: rbac_on)


def test_7_某个账号有没有凭证起草能力_按老板设置_没设按角色(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    from poc_pharma.shared import voucher_draft as vd
    _caps_world(monkeypatch, {})
    assert vd.can_use_for(EID7, 1, "boss") and vd.can_use_for(EID7, 2, "manager")
    assert not vd.can_use_for(EID7, 3, "sales")                                 # 出厂：员工没有
    _caps_world(monkeypatch, {("user", "3", "voucher"): True, ("role", "manager", "voucher"): False})
    assert vd.can_use_for(EID7, 3, "sales")                                     # 老板开给了这位员工
    assert not vd.can_use_for(EID7, 4, "sales")                                 # 没开的同事照旧没有
    assert not vd.can_use_for(EID7, 2, "manager")                               # 老板把经理的关了
    assert vd.can_use_for(EID7, 1, "boss")
    _caps_world(monkeypatch, {("user", "3", "voucher"): True}, rbac_on=False)   # 权限管控关着：只老板 + 经理（设置不生效）
    assert not vd.can_use_for(EID7, 3, "sales") and vd.can_use_for(EID7, 2, "manager")


def test_7_以某人视角看_凭证草稿页跟着能力走(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    from poc_pharma.shared import view_as as va
    assert ("凭证草稿", None, "cap:voucher") in va.PAGES and va.COND_NOTE["cap:voucher"].startswith("有「凭证起草」能力才有")
    _caps_world(monkeypatch, {("user", "3", "voucher"): True, ("role", "manager", "voucher"): False})

    def vis(role: str, uid: int) -> bool:
        pages = va._pages(role, org_on=False, has_team=False, org_admin=False, eid=EID7, uid=uid)
        return {p["page"]: p["visible"] for p in pages}["凭证草稿"]
    assert vis("sales", 3) and not vis("sales", 4) and not vis("manager", 2) and vis("boss", 1)
    _caps_world(monkeypatch, {})
    assert vis("manager", 2) and not vis("sales", 3)
    assert not va._cap_page_ok("no_such_cap", EID7, 3, "boss")                  # 不认识的能力组：不出现


async def test_7_侧栏判定只在与出厂角色不同时多带_与接口准入同一个函数(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    from poc_pharma import team_api
    from poc_pharma.shared import voucher_draft as vd

    async def noop() -> None:
        return None
    monkeypatch.setattr(team_api.org_route, "refresh", noop)
    monkeypatch.setattr(team_api.org_route, "snap_for", lambda eid: None)
    seen: list[dict] = []
    answers = {1: True, 2: True, 3: False}                                      # 出厂口径：老板 / 经理有，员工没有

    def fake_can(user: dict) -> bool:
        seen.append(user)
        return answers[int(user["user_id"])]
    monkeypatch.setattr(vd, "can_use", fake_can)
    for uid, role in ((1, "boss"), (2, "manager"), (3, "sales")):
        me = await team_api.team_me({"user_id": uid, "role": role, "enterprise_id": EID7})
        assert "nav_caps" not in me, role                                       # 一样 = 返回逐字段同原来
    answers.update({2: False, 3: True})                                         # 老板关了经理的、开给了员工
    assert (await team_api.team_me({"user_id": 2, "role": "manager", "enterprise_id": EID7}))["nav_caps"] == {"voucher": False}
    assert (await team_api.team_me({"user_id": 3, "role": "sales", "enterprise_id": EID7}))["nav_caps"] == {"voucher": True}
    assert len(seen) == 5
    src = (PKG / "insights_api.py").read_text(encoding="utf-8")
    assert "not vd.can_use(user)" in src                                        # 接口准入就是这个函数


def test_7_前端侧栏与页守卫按能力表_不再把凭证草稿写进角色表() -> None:
    app = (FE / "LiquidApp.tsx").read_text(encoding="utf-8")
    roles = app[app.index("const MENU_ROLES"):app.index("};", app.index("const MENU_ROLES"))]
    assert '"凭证草稿"' not in roles
    caps = app[app.index("const MENU_CAPS"):app.index("};", app.index("const MENU_CAPS"))]
    assert '"凭证草稿": { cap: "voucher", roles: ["boss", "manager"] }' in caps
    fn = app[app.index("const capNavOk = "):app.index("};", app.index("const capNavOk = "))]
    assert "orgMe?.nav_caps?.[c.cap]" in fn and 'typeof v === "boolean" ? v : c.roles.includes(myRole)' in fn
    assert "&& orgNavOk(it) && capNavOk(it)" in app                             # 侧栏
    assert "if (MENU_CAPS[pageKey] && !capNavOk(pageKey)) {" in app            # 页守卫（侧栏之外的入口进来也拦）
    for name in ("i18n_en.ts", "i18n_ms.ts"):
        d = (FE / name).read_text(encoding="utf-8")
        assert '"这一页需要老板给你开通对应的能力 · 请联系老板在「员工与权限」里设置":' in d
        assert '"有「凭证起草」能力才有（出厂老板和经理有，老板可以开给别人）":' in d


# ── 第 2 条：对话中枢收起的抽屉不可聚焦、应用外框不可滚动（整页不再被横向推走约 260px）───────────────────
def test_2_收起的会话抽屉不可聚焦也不可见_把手可用键盘打开() -> None:
    chat = (FE / "LiquidChat.tsx").read_text(encoding="utf-8")
    i = chat.index("<div ref={convBox} onMouseLeave={() => setSide(false)}")
    tag = chat[i:chat.index("}}>", i)]
    assert "inert={!side}" in tag and "aria-hidden={!side}" in tag
    assert 'visibility: side ? "visible" : "hidden"' in tag
    assert 'visibility 0s linear ${side ? "0s" : ".32s"}' in tag            # 滑出动画放完才隐藏、打开时立刻可见
    assert 'transform: side ? "translateX(0)" : "translateX(112%)"' in tag   # 滑动本身不变
    j = chat.index("<div onMouseEnter={() => setSide(true)}")
    handle = chat[j:chat.index("style={{", j)]
    assert 'role="button"' in handle and "tabIndex={side ? -1 : 0}" in handle and "onKeyDown=" in handle


def test_2_应用外框用不可滚动的裁剪_旧内核回落并复位() -> None:
    app = (FE / "LiquidApp.tsx").read_text(encoding="utf-8")
    i = app.index('<div className="qk-app-root"')
    tag = app[i:app.index("onClick={() => { if (phase === \"intro\") afterIntro(); }}", i)]
    assert 'position: "fixed", inset: 0' in tag and "overflow" not in tag.split("style={{", 1)[1]   # 内联不再写 overflow（会盖掉类）
    assert "el.scrollLeft = 0" in tag and "e.target === el" in tag
    css = (FE / "calm.css").read_text(encoding="utf-8")
    assert re.search(r"\.qk-app-root\s*\{\s*overflow:\s*hidden;\s*overflow:\s*clip;\s*\}", css)


# ── 第 1 条：「智能引导」与「快速开始」两处引导同一份判定（「暂不用飞书」算已处理）─────────────────────
def _node_ok() -> bool:
    import shutil
    import subprocess
    node = shutil.which("node")
    if not node:
        return False
    try:
        v = subprocess.run([node, "--version"], capture_output=True, text=True, timeout=10).stdout.strip().lstrip("v")
        major, minor = (int(x) for x in v.split(".")[:2])
        return (major, minor) >= (22, 6)
    except Exception:  # noqa: BLE001
        return False


def test_1_开箱四步的唯一判定_node对拍(tmp_path) -> None:  # type: ignore[no-untyped-def]
    import json
    import subprocess

    import pytest
    if not _node_ok():
        pytest.skip("需要 node ≥22.6（原生跑 .ts）")
    script = tmp_path / "guide.mjs"
    script.write_text(
        f'import * as R from {json.dumps(str(FE / "systemReport.ts"))};\n'
        r'''
const out = {};
const n = (steps) => steps.filter((s) => s.done).length;
// 录视频时的现场：新企业第一天——没接飞书、引导已走到「请上传资料」、七项检查只有员工一项过
const day1 = [
  { key: "kb", ok: false, detail: "还没有资料" }, { key: "product", ok: false }, { key: "staff", ok: true, detail: "1 名在职" },
  { key: "jinnang", ok: false }, { key: "redline", ok: false, detail: "还没核对" }, { key: "files", ok: true }, { key: "selftest", ok: false },
];
const gates1 = [{ key: "files", pass: true }, { key: "redline", pass: false, reason: "还没核对" }, { key: "selftest", pass: false }];
const st1 = { redis_ok: true, db_ok: true, feishu_configured: false };
const rows1 = R.allRows({ checks: day1, gates: gates1, st: st1, overseas: [], online: false });
const fs1 = rows1.find((r) => r.id === "channel:feishu").state === "ok";
const g1 = R.guideSteps({ launch: rows1, feishuOn: fs1, online: false, onb: { state: "needs_upload", internal: 0 } });
out.day1 = { n: n(g1), feishu: g1[0], kb: g1[1].done, redline: g1[2].done, live: g1[3].done };
// 还停在飞书那一步 / 引导状态读不到 → 不算跳过
out.atFeishu = R.guideSteps({ launch: rows1, feishuOn: false, online: false, onb: { state: "feishu_setup" } })[0];
out.noOnb = R.guideSteps({ launch: rows1, feishuOn: false, online: false, onb: null })[0];
// 新后端明说跳过了：引导状态已过期（none）也算
out.flagNone = R.guideSteps({ launch: rows1, feishuOn: false, online: false, onb: { state: "none", feishu_skipped: true } })[0];
out.noneNoFlag = R.guideSteps({ launch: rows1, feishuOn: false, online: false, onb: { state: "none" } })[0];
// 飞书真接上了：是「已接入」不是「暂不用」
out.live = R.guideSteps({ launch: rows1, feishuOn: true, online: false, onb: { state: "ready", feishu_skipped: true } })[0];
// 知识库一步：三行（有资料 / 处理完 / 自测）有一行没过就不算完成；都过才算
const mk = (kb, files, self, redline) => R.launchRows(
  [{ key: "kb", ok: kb }, { key: "files", ok: files }, { key: "selftest", ok: self }, { key: "redline", ok: redline }], []);
out.kbAll = R.guideSteps({ launch: mk(true, true, true, true), feishuOn: true, online: true, onb: null }).map((s) => s.done);
out.kbSelfFail = R.guideSteps({ launch: mk(true, true, false, true), feishuOn: true, online: true, onb: null })[1].done;
out.kbFilesFail = R.guideSteps({ launch: mk(true, false, true, true), feishuOn: true, online: true, onb: null })[1].done;
// 检查还没读到：红线不算完成；知识库按引导状态兜底
const blank = R.guideSteps({ launch: [], feishuOn: false, online: false, onb: { state: "ready", internal: 3 } });
out.blank = blank.map((s) => s.done);
console.log(JSON.stringify(out));
''', encoding="utf-8")
    r = subprocess.run(["node", "--experimental-strip-types", "--no-warnings", str(script)], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr[-800:]
    out = json.loads(r.stdout.strip().splitlines()[-1])
    assert out["day1"] == {"n": 1, "feishu": {"key": "feishu", "done": True, "skipped": True},
                           "kb": False, "redline": False, "live": False}      # 两处现在都数出 1/4
    assert out["atFeishu"] == {"key": "feishu", "done": False} and out["noOnb"] == {"key": "feishu", "done": False}
    assert out["flagNone"] == {"key": "feishu", "done": True, "skipped": True}
    assert out["noneNoFlag"] == {"key": "feishu", "done": False}
    assert out["live"] == {"key": "feishu", "done": True}
    assert out["kbAll"] == [True, True, True, True] and out["kbSelfFail"] is False and out["kbFilesFail"] is False
    assert out["blank"] == [True, True, False, False]


def test_1_弹窗与快速开始卡都只读同一份_各自不再另算() -> None:
    app = (FE / "LiquidApp.tsx").read_text(encoding="utf-8")
    assert "const guide = guideSteps({ launch: reportRows, feishuOn: feishuOnNow, online: onlineNow, onb: demo ? null : guideOnb });" in app
    assert 'const feishuOnNow = reportRows.find((r) => r.id === "channel:feishu")?.state === "ok";' in app
    assert "const stepDone = guide.map((s) => s.done);" in app
    assert "steps={guide} onb={demo ? null : guideOnb}" in app
    assert 'launch.find((r) => r.id === "launch:kb")?.state === "ok", launch.find(' not in app      # 卡片原来自己那套判定
    sg = (FE / "SmartGuide.tsx").read_text(encoding="utf-8")
    assert "api.onboarding()" not in sg and 'from "./api"' not in sg        # 弹窗不再自己另读一份引导状态
    for k in ("feishu", "kb", "redline", "live"):
        assert f'done: isDone("{k}")' in sg, k
    assert "fsSkipped" not in sg and "rlOk" not in sg


class _KV:
    def __init__(self) -> None:
        self.kv: dict[str, str] = {}

    async def set(self, k: str, v: str, ex: int | None = None) -> bool:
        self.kv[k] = v
        return True

    async def get(self, k: str):  # type: ignore[no-untyped-def]
        return self.kv.get(k)

    async def delete(self, k: str) -> int:
        return 1 if self.kv.pop(k, None) is not None else 0


async def test_1_后端记下暂不用飞书_引导状态过期后也带_接上飞书就清掉(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    from poc_pharma.shared import onboarding, webauth
    kv = _KV()

    async def _gr():  # type: ignore[no-untyped-def]
        return kv
    monkeypatch.setattr(webauth, "_get_redis", _gr)

    async def _noop(eid: int) -> None:
        await onboarding._set(int(eid), "needs_upload", {"total": 0, "internal": 0})
    monkeypatch.setattr(onboarding, "_begin_indexing", _noop)
    assert "feishu_skipped" not in await onboarding.state(9)                 # 没选过：回包逐字段同原来
    await onboarding._set(9, "feishu_setup", {"total": 0})
    assert "feishu_skipped" not in await onboarding.state(9)
    st = await onboarding.skip_feishu(9)
    assert st["state"] == "needs_upload" and st["feishu_skipped"] is True
    kv.kv.pop(onboarding._key(9))                                            # 引导状态 30 天后过期
    assert await onboarding.state(9) == {"state": "none", "speaker": "mi", "message": "", "feishu_skipped": True}
    assert "feishu_skipped" not in await onboarding.state(10)                # 别家企业不受影响
    await onboarding.feishu_config_done(9)                                   # 后来真接上了飞书
    assert "feishu_skipped" not in await onboarding.state(9)


# ── 第 5 条：经营概览客户主角卡改成浅色瓷面版（不做深色·不要发光圈·不要颗粒）─────────────────────────
def _css_rules(css: str, prefix: str) -> str:
    """样式表里所有选择器含 prefix 的规则，拼成一段（只看声明·不含注释）。"""
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    return "\n".join(m.group(0) for m in re.finditer(r"[^{}]*\{[^{}]*\}", css) if prefix in m.group(0).split("{", 1)[0])


def _css_rule(css: str, selector: str) -> str:
    """选择器正好等于 selector 的那些规则的声明（拼成一段）。"""
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    return "\n".join(m.group(2) for m in re.finditer(r"([^{}]*)\{([^{}]*)\}", css) if m.group(1).strip() == selector)


def test_5_主角卡的卡面是瓷面卡_样式里没有深色与发光() -> None:
    por = (FE / "porcelain.css").read_text(encoding="utf-8")
    assert ".qk-calm .qk-hero { background: var(--por-card); border: 1px solid var(--por-edge); box-shadow: var(--por-shadow) !important; }" in por
    rules = "\n".join(_css_rules((FE / f).read_text(encoding="utf-8"), sel)
                      for f in ("buttons.css", "porcelain.css", "pixel.css") for sel in (".qk-hero", ".qk-tier"))
    assert rules.count("{") >= 30                                              # 确实读到了这组规则
    for dark in ("#1b1735", "#13112a", "#0f0d22", "#231846", "#180f33", "#120b28", "#1d1838"):
        assert dark not in rules, f"主角卡样式里还有深色底 {dark}"
    assert "color: #fff" not in rules and "rgba(255, 255, 255, .6" not in rules   # 不再是白字
    # 不要发光圈：不许「偏移 0 0 + 模糊 N + 直接跟颜色」的彩色光晕（0 0 0 Npx 那种是描边焦点环，不算）
    assert not re.search(r"(?<!0 )\b0 0 [1-9]\d*px #", rules), "主角卡里不许有彩色光晕"
    assert re.search(r"(?<!0 )\b0 0 [1-9]\d*px #", "box-shadow: 0 0 8px #a78bfa")          # 这条正则认得出原来那种光晕
    assert "#a78bfa" not in rules
    assert "color: #18171d" in _css_rule((FE / "buttons.css").read_text(encoding="utf-8"), ".qk-hero")
    # 星图落在卡里的浅凹槽上（与点阵图的图表区同一做法）
    well = _css_rule((FE / "buttons.css").read_text(encoding="utf-8"), ".qk-hero-r")
    assert "var(--por-well" in well and "var(--por-well-shadow" in well and "border-radius: 14px" in well
    assert ".qk-calm .qk-tier .bar { background: var(--px-off); }" in (FE / "pixel.css").read_text(encoding="utf-8")


def test_5_星图用浅底配色_不画光晕不加颗粒_数字与圈层照旧() -> None:
    h = (FE / "OverviewHero.tsx").read_text(encoding="utf-8")
    code = _ts_code_only(h)
    assert "rgba(255,255,255" not in code and "#1d1838" not in code            # 没有白色半透明（那是深底上的画法）
    for banned in ("shadowBlur", "shadowColor", "createRadialGradient", "Math.random", "noise", "grain"):
        assert banned not in code, banned
    tiers = re.findall(r'k: "([^"]+)", r: \[[^\]]+\], w: [\d.]+, c: "(#[0-9a-f]{6})"', code)
    assert [k for k, _ in tiers] == ["VIP", "老客", "新客", "流失"]

    def lum(hexc: str) -> float:
        r, g, b = (int(hexc[i:i + 2], 16) for i in (1, 3, 5))
        return .2126 * r + .7152 * g + .0722 * b
    cols = [c for _, c in tiers]
    assert lum(cols[0]) < lum(cols[1]) < lum(cols[2]) < 205                    # 由深到浅的紫，最浅的一档在浅底上也看得见
    assert cols[3] == "#db2777"
    assert 'ctx.fillStyle = "#fff"; ctx.fill();' in code and 'ctx.fillStyle = "#18171d"; ctx.font = "500 17px' in code   # 中心白瓷圆盘 + 墨色数字
    assert "TIERS[0].r[0] * R - 7" in code                                     # 圆盘不压住最内圈的客户点
    assert "ctx.strokeRect(who.x - hl, who.y - hl, hl * 2, hl * 2)" in code    # 高亮 = 细方框，不是发光圈
    # 结构不动：三栏 / 分布条 / 数字滚动 / 空状态
    for keep in ('className="qk-hero-big"', 'className="qk-hero-strip"', "<CountUp text={String(cnt[tr.k])}", 't("暂无客户数据")',
                 "IntersectionObserver", "prefers-reduced-motion: reduce"):
        assert keep in h, keep


# ── 第 4 条：演示数据不写像真人 / 真公司的名字（一律明显的示例名）·不写真实邮箱与手机号 ──────────────────
# 换下去的旧名单（录视频时发现销售排行写着「李鑫镒 / 李娜 / 孙倩」）——前端源码与词典里都不许再出现
_REAL_LOOKING = ("李鑫镒", "李娜", "孙倩", "张敏", "王磊", "王芳", "王晓明", "李婷", "李伟", "周航", "刘洋", "陈立", "张伟",
                 "华康", "康泰", "惠通实业", "康明商贸", "康明连锁", "健安商贸", "信通商贸", "优选连锁", "仁济百货", "远航实业",
                 "明德贸易", "恒信百货", "宝丰", "仁和电器", "仁和医疗", "百姓缘", "同仁分销")
# 示例人名统一换成虚构英文名（各语言界面都原样显示，不再需要译名）
_SAMPLE_PEOPLE = {"Ethan Clarke", "Olivia Hayes", "Lucas Grant", "Mia Foster", "Noah Bennett", "Chloe Ward", "Ryan Cooper",
                  "Grace Miller", "Leo Parker", "Ava Collins", "Owen Hughes", "Ella Brooks", "Jack Turner", "老板"}
_OLD_SAMPLE = ("张三", "李四", "王五", "赵六", "孙七", "周八", "吴九", "郑十", "冯十一", "陈十二", "褚十三", "卫十四", "蒋十五",
               "示例商贸", "示例连锁", "样板连锁", "示例贸易", "示例商行", "样板门店", "样板实业")
# 设置页「联系我们」那一行已去掉（公司邮箱还没开好）——前端源码里不再有任何真实邮箱，这张放行名单清空
_REAL_MAIL_OK: set[str] = set()


def _fe_sources() -> list[Path]:
    return [p for p in FE.rglob("*") if p.suffix in (".ts", ".tsx") and p.name != "api-types.gen.ts"]


def test_4_前端源码与词典里没有换下去的真人名真公司名() -> None:
    files = _fe_sources()
    assert len(files) > 180
    bad = [(p.name, w) for p in files for w in _REAL_LOOKING if w in p.read_text(encoding="utf-8")]
    assert not bad, f"演示数据里又出现了像真人 / 真公司的名字：{bad[:8]}"


def test_4_销售排行等演示名单用的是示例名() -> None:
    app = (FE / "LiquidApp.tsx").read_text(encoding="utf-8")
    m = re.search(r"const topSales = demo \? \[(.*?)\]\s*:", app, flags=re.S)
    assert m, "找不到销售排行的演示数据"
    names = re.findall(r'\["([^"]+)", wan\(', m.group(1))
    assert names == ["Ethan Clarke", "Olivia Hayes", "Lucas Grant"]
    for name in ("ModuleDetail.tsx", "LiquidModules.tsx"):
        src = (FE / name).read_text(encoding="utf-8")
        i = src.index('{ user_id: 1, name: "老板", role: "boss", account: "boss@example.com"')
        emp = src[i:src.index("], pending_count", i)]
        people = re.findall(r'name: "([^"]+)"', emp)
        assert people and set(people) <= _SAMPLE_PEOPLE, (name, people)
        assert set(re.findall(r'account: "([^"]+)"', emp)) <= {"boss@example.com", "manager@example.com"}, name
    leftover = [(p.name, w) for p in _fe_sources() if not p.name.startswith("i18n_vendor")
                for w in _OLD_SAMPLE if w in p.read_text(encoding="utf-8")]
    assert not leftover, f"演示数据里还有换下去的中文示例名：{leftover[:8]}"


def test_4_前端不写真实邮箱与手机号_只许示例域名() -> None:
    mail = re.compile(r"[A-Za-z0-9._%+-]+@([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+)")
    phone = re.compile(r"(?<![\d.])1[3-9]\d{9}(?!\d)")
    bad_mail, bad_phone = [], []
    for p in _fe_sources():
        text = p.read_text(encoding="utf-8")
        for m in mail.finditer(text):
            dom = m.group(1).lower()
            if dom.endswith(("example.com", "example.org", "example.net")) or dom.split(".")[-1] in ("png", "jpg", "svg", "css", "js", "ts", "tsx"):
                continue
            if m.group(0).startswith(("2x@", "3x@")) or p.name in _REAL_MAIL_OK:
                continue
            bad_mail.append((p.name, m.group(0)))
        if p.parent.name != "locales":
            bad_phone += [(p.name, x) for x in phone.findall(text)]
    assert not bad_mail, f"前端里出现了不是示例域名的邮箱：{bad_mail[:8]}"
    assert not bad_phone, f"前端里出现了像真实手机号的数字：{bad_phone[:8]}"
    # 个人邮箱哪里都不许再出现（原来只放行设置页「联系我们」）
    real = [p.name for p in _fe_sources() if "@gmail.com" in p.read_text(encoding="utf-8")]
    assert not real and not _REAL_MAIL_OK, real
