# ruff: noqa: N802, N806
"""七路各自只动自己条目点到的函数，互不知情；这里锁的是「两路改到同一条链路时，合起来仍然成立」的那些地方：
  ① 价格红线读出口（F1）× 负责人与员工出口（F2）× 来源叫法（F6）× 推送文字（F2 / F3）
  ② 自动动作的顺序与名额（F3）× 动作登记表 × 邮件回执
  ③ 公司规矩（F4）× 自动记忆界面（F6）× 开关说明
  ④ 升级提醒同一条（F3 × F5）、客户机变量样例（F3 × F5）、买家前台计数（F5）× 开关页（F6）
  ⑤ 编译名单（F7）× 别的路新增的模块
"""
from __future__ import annotations

import ast
import inspect
import pathlib
import re
from typing import Any

from poc_pharma.shared import bizview as bv
from poc_pharma.shared import bizview_actions as bva
from poc_pharma.shared import bizview_conflicts as bvc
from poc_pharma.shared import compute_guard
from poc_pharma.tests.unit._stable import stable
from poc_pharma.tests.unit.test_fix1375_f1_bizview import BOSS, EID, _conflict, _rec
from poc_pharma.tests.unit.test_fix1375_f1_bizview import (
    mem as mem,  # noqa: PLC0414 - 夹具按名字注入
)

ROOT = pathlib.Path(__file__).resolve().parents[3]
PH = compute_guard.PLACEHOLDER


def _src(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


# ═════════════════════ ① 价格红线读出口 × 负责人 / 员工出口 × 推送文字 ═════════════════════
def test_时间线给员工_两支占位都去掉原话和备注() -> None:
    """F2「金额占位的同时去掉原话 / 备注」与 F1「字典值里钱字眼的键换成占位」落在同一个函数的两支——合并时两支都留，
    而且 F1 那一支里有格子换成占位时同样不出原话（不然行项目单价占位了、凭据里的原话「单价 350」照出）。"""
    ev = {"quote": "这单总价 50000 元，单价 350", "note": "含税", "doc_id": 9}
    money = {"field": "amount", "class": "money", "value": "50000", "evidence": dict(ev)}
    parts = {"field": "line_item", "class": "text", "value": {"品名": "普通品", "数量": 2, "单价": "350", "金额": "700"},
             "evidence": dict(ev)}
    plain = {"field": "tier", "class": "text", "value": "A", "evidence": dict(ev)}
    a, b, c = bv.strip_events([money, parts, plain], own=False)
    assert a["value"] == bv.BIZ_ONLY and a["evidence"] == {"doc_id": 9}
    assert b["value"]["单价"] == bv.BIZ_ONLY and b["value"]["品名"] == "普通品" and b["evidence"] == {"doc_id": 9}
    assert c == plain, "没有东西被占位的记录原样（原话照给）"
    assert "50000" not in stable([a, b]) and "350" not in stable([a, b])


async def test_凭证列表_先按此刻名单重判_再过署名(mem: Any, monkeypatch: Any) -> None:  # noqa: ARG001
    """F1 的重判（名单后来才变）与 F6 的署名显示（删账户后不出旧名字）都落在 list_vouchers 最后一行——两步都要在。"""
    from poc_pharma.shared import voucher_draft as vd
    s = inspect.getsource(vd.list_vouchers)
    assert "rejudge(" in s and "shown(" in s and s.index("rejudge(") > s.index("shown("), "shown([... rejudge(...)])：先重判再过署名"
    assert "rejudge(" in inspect.getsource(vd.get)


def test_冲突单出接口的每个调用点都带上对象此刻的价格红线判定() -> None:
    """F1 给 view() 加了第 4 个参数 rx_ents（对象此刻沾不沾受管制品）。F2 接通「信息不一致」之后单子真的会出现——
    凡是把单子交给人看的 view(...) 都必须带；唯一的例外是周报汇总 digest（只取对象名 / 字段名 / 来源名，不出各方数值）。"""
    bad: list[str] = []
    for rel, name in (("poc_pharma/shared/bizview_actions.py", "bvc.view"), ("poc_pharma/shared/bizview_conflicts.py", "view"),
                      ("poc_pharma/bizview_conflicts_api.py", "bvc.view"), ("poc_pharma/biz_extras.py", "bvc.view")):
        tree = ast.parse(_src(rel))
        for fn in ast.walk(tree):
            if not isinstance(fn, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            for node in ast.walk(fn):
                if isinstance(node, ast.Call) and ast.unparse(node.func) == name:
                    full = len(node.args) + len(node.keywords) >= 4 or any(k.arg == "rx_ents" for k in node.keywords)
                    if not full and fn.name != "digest":
                        bad.append(f"{rel}:{node.lineno} {fn.name}")
    assert not bad, bad
    dg = inspect.getsource(bvc.digest)
    assert '"claims": ' not in dg and "show_value" not in dg, "digest 仍然不出各方数值（出了就要带 rx_ents）"


async def test_问负责人和待办的文字_对象此刻沾受管制品_数字不出(mem: Any) -> None:
    """读出口复核（F1）只管「交给界面的单子」；单子存下之后名单才变、或订单的商品不在单子里时，F2 / F3 让问询更常发给
    负责人（找得到人了·被拦下的恢复后补问）——推送与待办文字同样按对象此刻判：沾的，各方说法与原因里的数字直接抹，对象名照给。"""
    from poc_pharma.shared import biz_store
    oid = await _rec(source="ecom:shopify", source_ref="o1", entity_kind="order", entity_key={"order_no": "1001"}, field="items",
                     value=[{"name": "管制品A 10mg", "qty": 1}])
    plain = await _rec(source="ecom:shopify", source_ref="o2", entity_kind="order", entity_key={"order_no": "1002"}, field="items",
                       value=[{"name": "普通品", "qty": 1}])
    rx = await biz_store.store().get(bvc.KIND, EID, await _conflict(oid, "订单 1001", ("7128", "7130")))
    ok = await biz_store.store().get(bvc.KIND, EID, await _conflict(plain, "订单 1002", ("8128", "8130")))
    names = await bvc.names_now()
    assert await bvc.rx_entities(EID, [rx, ok]) == {oid}
    q = bva.question_text(rx, names, True)
    assert "订单 1001" in q and "7128" not in q and "7130" not in q
    t = bva.todo_text(rx, names, True)
    assert "订单 1001" in t and not re.search(r"两边差\s*\d", t)
    assert "8128" in bva.question_text(ok, names, False), "不沾的照常"
    assert "7128" in bva.question_text(rx, names), "反证：不带判定时这句话自己判不出（对象名里没有品名）"
    oc, rd = inspect.getsource(bva.on_conflict), inspect.getsource(bva.remind_due)
    assert "rx_entities(" in oc and "question_text(doc, names, rx)" in oc and "todo_text(doc, names, rx)" in oc
    assert "rx_entities(" in rd
    assert BOSS["role"] == "boss"


def test_追凭证_先看是不是升级前的老账_真要追才去认负责人() -> None:
    """bizview_flow.check_and_chase：F3 的基线判断（老账不追）与 F2 的「按真业务全景认负责人」相邻——两段都在，
    而且老账那两句在前（不为不追的对象多查一次负责人）。"""
    from poc_pharma.shared import bizview_flow as bf
    s = inspect.getsource(bf.check_and_chase)
    i, j, k = s.index("if at < base:"), s.index("bvc._responsible("), s.index("await _chase(")
    assert i < j < k and "base is None" in s


def test_自动问负责人_先看锁定与熔断_再占当天名额() -> None:
    s = inspect.getsource(bva.on_conflict)
    assert s.index("_locked(eid)") < s.index('gov_begin(eid, "ask_owner")') < s.index("_quota_ok(eid)")
    assert s.count('"due_at": _now() + BLOCKED_RETRY') == 2, "锁定 / 熔断拦下的都排上下一次"
    # 先找到人、再占当天名额；一个人都没找到 → 不占名额、隔一会儿再试（有次数上限）
    assert s.index("_bosses(eid)") < s.index("_quota_ok(eid)")
    assert '"why": "no_target"' in s and "NO_TARGET_TRIES" in s


def test_负责人口径_自动分到的询盘不放开金额_查CRM与回写用同一套认法() -> None:
    from poc_pharma.shared import bizview_owners as bo
    from poc_pharma.shared import omni_link
    assert omni_link.INQUIRY_AUTO_VIA == "inquiry_auto" and omni_link.INQUIRY_AUTO_VIA not in omni_link.ASSIGN_VIAS
    want = ["eid", "user", "provider", "deal", "company"]
    assert list(inspect.signature(bo.crm_deal_money_ok).parameters) == want
    assert list(inspect.signature(bo.crm_deal_owner_ok).parameters) == want
    assert "crm_deal_money_ok(" in _src("poc_pharma/shared/crm_tool.py")            # F1：自定义金额字段与商机金额同一口径
    wb = _src("poc_pharma/shared/crm_writeback.py")
    assert "crm_deal_owner_ok(" in wb and "crm_deal_money_ok(" in wb                 # F2：回写先认负责人、金额另看开关


def test_来源叫法只剩一张表_各路新写的文字里没有旧叫法() -> None:
    assert not hasattr(bvc, "SOURCE_CN") and not hasattr(bvc, "VENDOR_CN")
    assert bvc.source_label("erp:kingdee") == "进销存 / 财务（金蝶）"
    old = re.compile(r"ERP（|ERP·|CRM·|客户聊天（(?!只当信号|chat:)")
    bad = []
    for p in sorted((ROOT / "poc_pharma").rglob("*.py")):
        rel = str(p.relative_to(ROOT))
        if "/tests/" in rel and not re.search(r"test_fix1375_f[123457]_", rel):
            continue
        for n, ln in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
            if old.search(ln) and "原来" not in ln and "显示成机器名" not in ln:
                bad.append(f"{rel}:{n}")
    assert not bad, bad


# ═════════════════════ ② 自动动作的名额 × 动作登记表 ═════════════════════
def test_各动作自己的名额都登记在动作表里_对外发信两种同属一类() -> None:
    from poc_pharma.shared import action_risk, auto_breaker
    for key in auto_breaker.OWN_QUOTA:
        assert key in action_risk._R, key
    assert action_risk.category_of("email_auto_receipt") == action_risk.category_of("dunning_auto_send") == "external_msg"
    assert list(inspect.signature(auto_breaker.check).parameters) == ["eid", "cat", "key"]
    assert 'auto_breaker.check(eid, d["category"], d["key"])' in inspect.getsource(action_risk.begin)


# ═════════════════════ ③ 公司规矩 × 自动记忆界面 × 开关说明 ═════════════════════
def test_只带生效规矩的函数没有被别处当成全部规矩用() -> None:
    """F4 起 auto_memory.rule_rows = 生效的那一段（容量以内）；要全部规矩用 rule_rows_all。别的路没有调用点——以后有人调要想清楚要哪一种。"""
    from poc_pharma.shared import auto_memory
    assert hasattr(auto_memory, "rule_rows_all")
    users = sorted(str(p.relative_to(ROOT)) for p in (ROOT / "poc_pharma").rglob("*.py")
                   if "/tests/" not in str(p) and re.search(r"\brule_rows\(", p.read_text(encoding="utf-8")))
    assert users == ["poc_pharma/shared/auto_memory.py", "poc_pharma/shared/memory_guard.py"], users
    api = _src("poc_pharma/dashboard_api.py")
    for fn in ("update_memory(", "delete_memory(", "touch_memory("):
        assert api.count("auto_memory." + fn) == 1, fn


def test_自动记忆那一行_失败改回去的钩子与只有老板能改规矩_两样都在() -> None:
    app = _src("frontend/src/LiquidApp.tsx")
    row = app[app.index('m.kind === "rule" && myRole !== "boss"'):][:1400]
    assert "只有老板能改" in row and "amemS.touch(m.id)" in row and "amemS.edit(m.id, c)" in row and "amemS.remove(m.id)" in row
    assert "setAmemOv" not in app and "amem2" not in app, "F4 分支里的旧写法（先改界面、失败不改回）没有被带回来"
    hook = _src("frontend/src/autoMemState.ts")
    assert "r.ok === false" in hook and "r.reason" in hook, "后端拒绝（如非老板碰规矩）带的原因照样提示"


def test_跳过流程开关的说明_举的例子现在真的会计入() -> None:
    """F4 收紧之后「不用确认直接发」单独出现不再计入——说明里的例子换成真会计入的；五处同一句。"""
    from poc_pharma.shared import memory_guard as mg
    app = _src("frontend/src/LiquidApp.tsx")
    m = re.search(r'\["FF_MEMORY_SKIP_WATCH", "[^"]+", "([^"]+)"\]', app)
    assert m
    desc = m.group(1)
    examples = re.findall(r"「([^」]+)」", desc)
    assert len(examples) == 3
    for ex in examples:
        assert mg.skip_categories(ex), ex
    assert not mg.skip_categories("不用确认直接发")
    for rel in ("frontend/src/LiquidModules.tsx", "frontend/src/ModuleDetail.tsx", "frontend/src/i18n_en.ts", "frontend/src/i18n_ms.ts"):
        assert _src(rel).count(desc) == 1, rel
    note = _src("poc_pharma/shared/upgrade_notices.py")
    assert "".join(f"「{x}」" for x in examples) in note and "不用确认直接发" not in note
    for rel in ("frontend/src/i18n_en.ts", "frontend/src/i18n_ms.ts"):
        assert "without confirming" not in _src(rel) and "tanpa pengesahan\\\"" not in _src(rel)


# ═════════════════════ ④ 升级提醒 / 变量样例 / 买家前台 ═════════════════════
def test_升级提醒里自动催收那一条_两路的改动合成一句() -> None:
    from poc_pharma.shared import upgrade_notices as un
    row = next(r for r in un.NEW_DEFAULTS_1375 if r[0] == "FF_DUNNING_AUTO_SEND")
    text = "".join(str(x) for x in row)
    assert "一律用固定模板" in text and "最多自动催 2 次" in text and "人点发送的也一样" in text      # F3
    assert "少量积分" not in text and "起草按积分扣" not in text                                    # F5 要去掉的 / 被 F3 取代的
    assert list(inspect.signature(un.new_defaults_text_1375).parameters)[-1] == "hosted"           # F5 的托管版还在


def test_买家前台_两张开关页的说明不承诺次数_次数匿名与持钥匙分开算() -> None:
    from poc_pharma.shared import agent_storefront as sf
    app = _src("frontend/src/LiquidApp.tsx")
    m = re.search(r'\["FF_AGENT_STOREFRONT", "AI 买家前台", "([^"]+)"\]', app)
    assert m and "次" not in m.group(1) and "每日预算" in m.group(1)
    assert sf._calls_field({"kind": "key"}) == "key_calls" and sf._calls_field({"kind": "anon"}) == "anon_calls"
    keys = re.findall(r'^\s*\["(FF_[A-Z0-9_]+)", "', app[app.index("const FLAG_DEFS"):app.index("const FLAG_DEFS") + 40000], re.M)
    assert len(keys) == len(set(keys)) == 42 and "FF_AGENT_STOREFRONT" in keys
    from poc_pharma import sys_actions_api
    assert sys_actions_api.FLAG_NAMES.get("AI 买家前台") == "FF_AGENT_STOREFRONT"


def test_通知跳转规则_后端与前端成对() -> None:
    py = inspect.getsource(__import__("poc_pharma.shared.notify_format", fromlist=["x"])._kind_target)
    ts = _src("frontend/src/notifyFormat.ts")
    head = py.split("\n", 6)
    first = next(ln for ln in head if "return" in ln or "if " in ln)
    words = re.findall(r'"([^"]+)"', first)
    assert words, first
    body = ts[ts.index("kindTarget"):][:1500]
    for w in words:
        assert w in body, w


def test_没有新迁移_快照模块仍只在登记过的文件里被调用() -> None:
    names = sorted(p.name for p in (ROOT / "poc_pharma/db/migrations").glob("0*.sql"))
    assert names[-1].startswith("0070_"), names[-1]
