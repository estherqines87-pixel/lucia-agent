"""SOP 流程引擎（借鉴④）契约锁：模板/凭据推进(不听AI自述)/人工留痕/卡步/价格红线正交。"""
from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path

from poc_pharma.shared import flow_engine as fe


class FakeConn:
    """内存版 flow_instances + 可配置的副作用凭据（画像/协议/订单）。"""

    def __init__(self):
        self.flows: dict[int, dict] = {}
        self.next_id = 1
        self.profile_subjects: set[str] = set()
        self.agreement_subjects: set[str] = set()
        self.order_subjects: set[str] = set()
        self.idle_s = 0.0
        self.executed: list[str] = []

    async def execute(self, sql, *a):
        self.executed.append(sql)
        if sql.startswith("UPDATE flow_instances"):
            cur, hist, status, fid, orig = a       # 复核:带乐观守卫的五参形态
            f = self.flows[fid]
            if f["current_step"] != orig:
                return "UPDATE 0"                  # 巡检窗口被人工推进 → 守卫拒绝覆盖
            f.update(current_step=cur, step_history=hist, status=status)  # 存str=asyncpg口径
        return "UPDATE 1" if sql.startswith("UPDATE") else "OK"

    async def fetch(self, sql, *a):
        return [dict(f) for f in self.flows.values() if f["status"] == "running"]

    async def fetchrow(self, sql, *a):
        now = datetime.now(UTC)
        if "FROM customer_profiles" in sql:
            return {"updated_at": now} if a[0] in self.profile_subjects else None
        if "customer_agreements" in sql:
            return {"created_at": now} if a[0] in self.agreement_subjects else None
        if "FROM orders" in sql:
            return {"order_date": now} if a[0] in self.order_subjects else None
        if sql.startswith("SELECT flow_id, current_step FROM flow_instances"):
            for f in self.flows.values():
                if f["template_key"] == a[0] and f["subject"] == a[1] and f["status"] == "running":
                    return {"flow_id": f["flow_id"], "current_step": f["current_step"]}
            return None
        if sql.startswith("INSERT INTO flow_instances"):
            fid = self.next_id
            self.next_id += 1
            self.flows[fid] = {"flow_id": fid, "template_key": a[0], "subject": a[1],
                               "current_step": 0, "status": "running", "started_by": a[2],
                               "enterprise_id": a[3], "step_history": "[]",
                               "updated_at": now}
            return {"flow_id": fid}
        if "idle_s" in sql:
            f = self.flows.get(a[0])
            return None if not f else {"current_step": f["current_step"], "status": f["status"],
                                       "updated_at": now, "idle_s": self.idle_s}
        if sql.startswith("SELECT current_step, status FROM flow_instances"):
            f = self.flows.get(a[0])
            return None if not f else {"current_step": f["current_step"], "status": f["status"]}
        if "WHERE subject=" in sql and "SELECT *" in sql:
            for f in self.flows.values():
                if f["subject"] == a[0] and f["status"] == "running":
                    return dict(f)
            return None
        return None


class _Ctx:
    def __init__(self, conn):
        self.conn = conn

    async def __aenter__(self):
        return self.conn

    async def __aexit__(self, *a):
        return False


def _use(monkeypatch, conn):
    monkeypatch.setattr(fe, "get_connection", lambda: _Ctx(conn))


def test_模板_首发新客户开发_五步齐() -> None:
    t = fe.load_template("new_customer")
    assert t and len(t["steps"]) == 5
    assert [s["check"] for s in t["steps"]] == [
        "customer_profile", "manual", "manual", "customer_agreement", "first_order"]
    assert fe.load_template("不存在的模板") is None
    assert any(x["key"] == "new_customer" for x in fe.list_templates())


async def test_建流程_与重复保护(monkeypatch) -> None:
    conn = FakeConn()
    _use(monkeypatch, conn)
    r = await fe.create_flow("new_customer", "协和医院", operator="ou_s")
    assert r["flow_id"] == 1 and r["step"] == "线索与画像"
    r2 = await fe.create_flow("new_customer", "协和医院")
    assert r2.get("exists") is True and "已在进行中" in r2["note"]


async def test_自动推进_只认库里真凭据_连推到manual步停(monkeypatch) -> None:
    conn = FakeConn()
    _use(monkeypatch, conn)
    await fe.create_flow("new_customer", "协和医院")
    r = await fe.scan_and_advance()
    assert r["advanced"] == []                      # 库里没画像 → AI 说破天也不推进
    conn.profile_subjects.add("协和医院")           # 画像真落库了
    r = await fe.scan_and_advance()
    assert any("线索与画像 ✅" in e for e in r["advanced"])
    assert conn.flows[1]["current_step"] == 1       # 停在 manual 步(拜访)不越权自动过


async def test_人工推进_必须带说明_连推auto步(monkeypatch) -> None:
    conn = FakeConn()
    _use(monkeypatch, conn)
    await fe.create_flow("new_customer", "协和医院")
    conn.flows[1]["current_step"] = 1               # 已到拜访(manual)步
    assert "error" in await fe.manual_advance("协和医院", "")   # 无说明拒推(留痕用)
    conn.agreement_subjects.add("协和医院")         # 协议凭据已在库(第4步 auto)
    r = await fe.manual_advance("协和医院", "已上门拜访,对接人王主任", operator="ou_s")
    assert r["ok"] and r["step_done"] == "拜访对接"
    assert r["next"] == "报价方案"                  # 报价也是 manual → 连推停在它前面
    hist = json.loads(conn.flows[1]["step_history"])
    assert any("人工确认：已上门拜访" in h["evidence"] for h in hist)


async def test_全步走完_状态done(monkeypatch) -> None:
    conn = FakeConn()
    _use(monkeypatch, conn)
    await fe.create_flow("new_customer", "仁济药房")
    conn.flows[1]["current_step"] = 2               # 到报价(manual)
    conn.agreement_subjects.add("仁济药房")
    conn.order_subjects.add("仁济药房")
    r = await fe.manual_advance("仁济药房", "报价单已发客户确认")
    assert r["next"] == "已全部完成 🎉"
    assert conn.flows[1]["status"] == "done"


async def test_卡步超SLA_点名带责任角色(monkeypatch) -> None:
    conn = FakeConn()
    _use(monkeypatch, conn)
    await fe.create_flow("new_customer", "协和医院")
    conn.idle_s = 4 * 86400                          # 第1步 sla=3天 → 卡
    r = await fe.scan_and_advance()
    assert r["stuck"] and r["stuck"][0]["subject"] == "协和医院"
    assert r["stuck"][0]["role"] == "sales" and r["stuck"][0]["idle_days"] >= 4


async def test_flow_status_进度可读(monkeypatch) -> None:
    conn = FakeConn()
    _use(monkeypatch, conn)
    await fe.create_flow("new_customer", "协和医院")
    rows = await fe.flow_status("协和医院")
    assert rows and rows[0]["progress"] == "0/5" and rows[0]["current_step"] == "线索与画像"


def test_价格红线正交_引擎与模板零价格逻辑() -> None:
    src = Path(fe.__file__).read_text(encoding="utf-8")
    assert not re.search(r"agreed_price|unit_price|total_amount|applicable_price", src)
    tpl = (Path(fe.__file__).resolve().parents[1] / "flows" / "new_customer.yaml").read_text(encoding="utf-8")
    assert not re.search(r"\d+\s*元|price|¥", tpl)
    # 出厂面锁：YAML 注释不经 .py 剥离直接随镜像出厂——黑话零容忍(审计抓过一次)
    assert not re.search(r"价格红线|知识包|人设配置|Lucia|后台|复核|克劳德|(?i:claude|anthropic)", tpl)


# ── Nova 三工具接线 + 权限/风险归类 ──
def test_Nova流程三工具_登记与风险归类() -> None:
    from poc_pharma.agents.orchestrator.tool_runner import NOVA_TOOLS
    from poc_pharma.shared import tool_risk
    names = {t["name"] for t in NOVA_TOOLS}
    assert {"start_flow", "flow_status", "advance_flow"} <= names
    assert tool_risk.tier_of("flow_status") == "read"
    assert tool_risk.tier_of("start_flow") == "op"


def test_rbac_流程权限_业务角色可推_只读只能查(monkeypatch) -> None:
    import json as _json

    from poc_pharma.shared import rbac
    from poc_pharma.shared.operator_context import current_operator
    monkeypatch.setenv("FF_RBAC", "1")
    monkeypatch.setenv("RBAC_MEMBERS", _json.dumps({"ou_s": "sales", "ou_d": "default"}))
    rbac._ROLE_CACHE.clear()
    try:
        current_operator.set("ou_s")
        assert rbac.can_use("start_flow") and rbac.can_use("advance_flow")
        current_operator.set("ou_d")
        assert rbac.can_use("flow_status") is True      # 查进度=只读级
        assert rbac.can_use("start_flow") is False      # 启动流程=业务角色才行
    finally:
        rbac._ROLE_CACHE.clear()
        current_operator.set("")


async def test_分发_start_flow真调引擎(monkeypatch) -> None:
    from poc_pharma.agents.orchestrator import tool_runner as tr
    called: dict = {}

    async def fake_create(template, customer, op, eid=None):
        called.update(template=template, customer=customer)
        return {"flow_id": 1}
    monkeypatch.setattr("poc_pharma.shared.flow_engine.create_flow", fake_create)

    async def fake_eid(chat_id=None, operator=None):
        return None
    monkeypatch.setattr("poc_pharma.shared.tenant.current_eid", fake_eid)
    r = await tr.run_project_tool("start_flow", {"customer": "协和医院"})
    assert r == {"flow_id": 1} and called["template"] == "new_customer"

# ── 对抗复核修复锁（一网打尽） ──
def test_复核锁_Nova全部非转接工具走真实分发可达() -> None:
    """agent.py 按 PROJECT_TOOL_NAMES 分发——NOVA 每个非 route 工具必须在名单里,漏一个=该工具在生产上只会得到「未知转接工具」。"""
    from poc_pharma.agents.orchestrator.tool_runner import NOVA_TOOLS, PROJECT_TOOL_NAMES, ROUTE_MAP
    for tool in NOVA_TOOLS:
        name = tool["name"]
        assert name in ROUTE_MAP or name in PROJECT_TOOL_NAMES, f"{name} 分发不可达"


async def test_复核锁_没推进不碰updated_at_SLA时钟不归零(monkeypatch) -> None:
    """manual 步卡着时,巡检绝不 UPDATE(否则 idle 天天归零·超时点名永不触发)。"""
    conn = FakeConn()
    _use(monkeypatch, conn)
    await fe.create_flow("new_customer", "协和医院")
    conn.executed.clear()
    await fe.scan_and_advance()          # 无画像凭据 → 零推进
    assert not any(s.startswith("UPDATE flow_instances") for s in conn.executed)


async def test_复核锁_乐观守卫_巡检不覆盖并发人工推进(monkeypatch) -> None:
    conn = FakeConn()
    _use(monkeypatch, conn)
    await fe.create_flow("new_customer", "协和医院")
    conn.profile_subjects.add("协和医院")
    stale = dict(conn.flows[1])           # 巡检拿到的旧快照(current_step=0)
    conn.flows[1]["current_step"] = 1     # 窗口内被人工推进到 1
    tpl = fe.load_template("new_customer")
    ev = await fe._advance_one(conn, stale, tpl)
    assert ev == []                        # 守卫拒绝 → 本轮作废不覆盖
    assert conn.flows[1]["current_step"] == 1   # 人工推进的结果原封不动


async def test_复核锁_jsonb字符串history不被打散(monkeypatch) -> None:
    """asyncpg 返回 str——推进后 history 必须是合法 JSON 数组而非单字符垃圾。"""
    conn = FakeConn()
    _use(monkeypatch, conn)
    await fe.create_flow("new_customer", "协和医院")
    conn.profile_subjects.add("协和医院")
    await fe.scan_and_advance()
    hist = json.loads(conn.flows[1]["step_history"])
    assert isinstance(hist, list) and hist and hist[0]["step"] == "profile"
    assert "evidence" in hist[0]           # 凭据留痕完好


async def test_复核锁_多租户不发飞书镜像(monkeypatch) -> None:
    """中央多租户栈镜像表无企业维度 → 必须整体跳过。"""
    monkeypatch.setenv("FEISHU_APP_ID", "cli_x")

    async def multi():
        return True
    monkeypatch.setattr("poc_pharma.shared.tenant.is_multi_tenant", multi)

    async def boom(*a, **k):
        raise AssertionError("多租户不该走到 mirror_flow")
    monkeypatch.setattr("poc_pharma.feishu.flow_board.mirror_flow", boom)
    await fe._mirror_state("协和医院", fe.load_template("new_customer"), 0, "running")

