"""行为锁。

覆盖：审批闭环解锁(consume_approved+回执)、export-all 流式化、经营概览租户过滤、
多租户全栈面写闸、/ask+翻译限流、402 结构化分型、审查员接流式、通知按企业分桶、
notify_oncall 秘书队列计入送达。源码级锁 + 关键路径运行时锁。
"""
from __future__ import annotations

from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]   # poc_pharma/
DASH = (ROOT / "dashboard_api.py").read_text(encoding="utf-8")


# ── 1. 审批闭环：已批准 → 核销放行一次 ──

class _FakeConn:
    def __init__(self, rows=None, updated=None):
        self.rows, self.updated = rows or [], updated

    async def fetch(self, sql, *a):
        return self.rows

    async def fetchrow(self, sql, *a):
        return self.updated

    async def execute(self, sql, *a):
        return None


class _FakeAcquire:
    def __init__(self, conn):
        self.conn = conn

    async def __aenter__(self):
        return self.conn

    async def __aexit__(self, *a):
        return False


@pytest.mark.asyncio
async def test_已批准单_核销放行一次(monkeypatch):
    from poc_pharma.shared import approval_gate as ag
    monkeypatch.setenv("APPROVAL_GATE", "1")
    monkeypatch.setattr(ag, "_schema_ready", True)
    # Redis 不可达 → 放行窗跳过，走 DB 判定（fail-closed 不影响主放行）
    row = {"ticket_id": 9, "task_text": "给XX出30万的合同", "status": "APPROVED",
           "chat_id": "oc_1", "agent": "sales", "comment": ""}
    conn = _FakeConn(rows=[row], updated=row)
    monkeypatch.setattr(ag, "get_connection", lambda: _FakeAcquire(conn))
    got = await ag.consume_approved("oc_1", "给XX出30万的合同")
    assert got and got["ticket_id"] == 9

    # 没有已批单 → None（维持拦截）
    conn2 = _FakeConn(rows=[], updated=None)
    monkeypatch.setattr(ag, "get_connection", lambda: _FakeAcquire(conn2))
    assert await ag.consume_approved("oc_1", "给XX出30万的合同") is None

    # 并发下 UPDATE 落空（被别处核销）→ None
    conn3 = _FakeConn(rows=[row], updated=None)
    monkeypatch.setattr(ag, "get_connection", lambda: _FakeAcquire(conn3))
    assert await ag.consume_approved("oc_1", "给XX出30万的合同") is None


@pytest.mark.asyncio
async def test_核销_相似文案也认_单测旁路(monkeypatch):
    from poc_pharma.shared import approval_gate as ag
    monkeypatch.setattr(ag, "_schema_ready", True)
    row = {"ticket_id": 3, "task_text": "帮我给康泰连锁出30万的组合方案合同",
           "status": "APPROVED", "chat_id": "oc_2", "agent": "sales", "comment": ""}
    conn = _FakeConn(rows=[row], updated=row)
    monkeypatch.setattr(ag, "get_connection", lambda: _FakeAcquire(conn))
    monkeypatch.setenv("APPROVAL_GATE", "1")
    got = await ag.consume_approved("oc_2", "帮我给康泰连锁出 30万 的组合方案合同")   # 重敲只差空格（≥0.9）
    assert got and got["ticket_id"] == 3
    # 措辞改得多了（0.86）就不是同一句——不核销，调用方会新建单
    assert await ag.consume_approved("oc_2", "给康泰连锁出 30万 组合方案合同") is None
    monkeypatch.setenv("APPROVAL_GATE", "0")   # 单测旁路口径与 attach 一致
    assert await ag.consume_approved("oc_2", "帮我给康泰连锁出 30万 的组合方案合同") is None


def test_五个拦截点_全部接了核销放行():
    files = ["agents/sales/agent.py", "agents/client/agent.py", "agents/cockpit/agent.py",
             "agents/secretary/agent.py", "agents/orchestrator/agent.py"]
    for f in files:
        src = (ROOT / f).read_text(encoding="utf-8")
        assert "consume_approved" in src, f"{f} 未接核销放行"
        # 核销检查必须在 attach_approval_ticket（建单拦截）之前
        assert src.index("consume_approved") < src.index("attach_approval_ticket"), f
    # 批/驳回执：Dashboard 一键批与飞书批都要回执经办人
    assert "notify_requester" in DASH
    assert "notify_requester" in (ROOT / "main.py").read_text(encoding="utf-8")


# ── 2. export-all：逐件取+落盘+线程池（绝不整库 BytesIO）──

def test_export_all_流式化_不整库进内存():
    seg = DASH[DASH.index("async def export_all_data"):]
    seg = seg[:seg.index("@router", 100)]
    assert "SELECT source_name, mime, bytes FROM kb_originals" not in seg, "整库 fetch 复辟"
    assert "NamedTemporaryFile" in seg and "to_thread" in seg and "FileResponse" in seg
    assert "BackgroundTask" in seg   # 发完清理临时文件


# ── 3. 经营概览租户过滤 + 财务报表显式 eid ──

def test_summary_全部SQL过租户过滤():
    seg = DASH[DASH.index("async def fetch_dashboard_summary"):]
    seg = seg[:seg.index("@router")]
    assert seg.count("tenant_and") >= 3   # orders/customers/products/recent 共用三组 params
    assert 'eid=user.get("enterprise_id")' in DASH[DASH.index("async def dashboard_summary"):][:400]
    fin = (ROOT / "agents/cockpit/capabilities/financial_report.py").read_text(encoding="utf-8")
    assert "eid: int | None = None" in fin
    assert DASH.count('generate_financial_report(30, eid=user.get("enterprise_id"))') == 2
    assert 'generate_financial_report(int(days), eid=user.get("enterprise_id"))' in DASH


# ── 4. 多租户全栈面写闸 ──

def test_多租户写闸_红线移除_级别_开关_共享库():
    assert "async def _deny_on_multi_tenant" in DASH
    assert "async def _deny_shared_scope_write" in DASH
    for fn, marker in [("redline_remove", '_deny_on_multi_tenant("红线名单的移除")'),
                       ("redline_set_level", '_deny_on_multi_tenant("红线级别的调整")')]:
        seg = DASH[DASH.index(f"async def {fn}"):][:900]
        assert marker in seg, fn
    # set_flag 已从"一刀切禁改"升级为企业覆盖层：多租户写 settings:ent:{eid}（只影响自己家），解析不出企业仍拒改——绝不落回
    # 全局键。
    seg = DASH[DASH.index("async def set_flag"):][:1400]
    assert "eid=int(eid) if eid is not None else None" in seg, "set_flag 须按企业覆盖写"
    assert "无法调整功能开关" in seg, "解析不出企业必须拒改"
    for fn in ("kb_clear_scope", "kb_delete_source", "kb_set_sensitivity"):
        seg = DASH[DASH.index(f"async def {fn}"):][:900]
        assert "_deny_shared_scope_write" in seg, fn


# ── 5. 限流：/ask 与翻译端点 ──

def test_ask与翻译_接限流():
    assert "async def _rate_limit" in DASH
    seg = DASH[DASH.index("async def dashboard_ask"):][:2200]
    assert 'askrate:{eid}:{uid}' in seg
    seg2 = DASH[DASH.index("async def i18n_translate"):][:900]
    assert "i18nrate" in seg2


# ── 6. 402 结构化分型：断供 402 必带 X-QK-402 头 ──

def test_断供402_带结构化头():
    # 旧共享口令 DASHBOARD_TOKEN 分支（带其中一处 402 头）已删，剩会话断供两处
    assert DASH.count('"X-QK-402": "suspend"') >= 2


# ── 7. 通知按企业分桶 + notify_oncall 秘书队列计入送达 ──

@pytest.mark.asyncio
async def test_通知分桶_多租户failclosed(monkeypatch):
    from poc_pharma.shared import secretary_outbox as so
    from poc_pharma.shared import tenant

    async def _multi():
        return True
    monkeypatch.setattr(tenant, "is_multi_tenant", _multi)
    assert await so._eid_sfx(5) == ":5"
    assert await so._eid_sfx(None) is None     # 多租户无归属 → fail-closed
    assert await so.drain_dashboard(eid=None) == []
    assert await so.center_history(eid=None) == []
    assert await so.center_clear(eid=None) is False

    async def _single():
        return False
    monkeypatch.setattr(tenant, "is_multi_tenant", _single)
    assert await so._eid_sfx(None) == ""       # 单租户键名不变=零改动


@pytest.mark.asyncio
async def test_notify_oncall_无webhook时秘书队列算送达(monkeypatch):
    from poc_pharma.shared import ops_notify, secretary_outbox
    monkeypatch.delenv("FEISHU_ONCALL_WEBHOOK", raising=False)

    async def _ok(text, from_agent="team", eid=None):
        return True
    monkeypatch.setattr(secretary_outbox, "notify_secretary", _ok)
    assert await ops_notify.notify_oncall("积分不足提醒") is True   # 原来恒 False→提醒日弹4次

    async def _fail(text, from_agent="team", eid=None):
        return False
    monkeypatch.setattr(secretary_outbox, "notify_secretary", _fail)
    assert await ops_notify.notify_oncall("积分不足提醒") is False


# ── 8. 审查员接流式 + 深研非流式兜底 ──

def test_深研非流式_不裸500():
    seg = DASH[DASH.index("async def kb_research("):]
    seg = seg[:seg.index("@router")]
    assert "研究中断" in seg and "except Exception" in seg
