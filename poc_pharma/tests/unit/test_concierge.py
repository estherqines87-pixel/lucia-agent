"""对外 AI 客服 Ann 测试：外部上报门/价格红线继承/许可门/隔离。全 mock。"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

from poc_pharma.agents.concierge import external_gate
from poc_pharma.agents.concierge.agent import CONCIERGE_TOOLS, PharmaConciergeAgent
from poc_pharma.shared.instance_gate import (
    license_ok,  # 对外客服不再看它（service.license_ok 已删）·这里测整实例许可门本身
)

# ── 外部上报门 ──

def test_上报门分类_返点优先于大单() -> None:
    assert external_gate.classify("能给多少返点？") == "rebate"
    assert external_gate.classify("我们想大批量采购，长期供货") == "bulk"
    assert external_gate.classify("大单合作，回扣怎么算") == "rebate"  # 合规优先
    assert external_gate.classify("维生素C片多少钱") is None  # 正常咨询不拦


def test_上报门话术_绝不承诺() -> None:
    r = external_gate.reply_for("rebate")
    assert "不设任何形式的返点" in r and "合同" in r and "Ann" in r
    b = external_gate.reply_for("bulk")
    assert "人工" in b and "顾问" in b
    for bad in ("可以给", "没问题", "再谈", "好商量"):
        assert bad not in r and bad not in b


async def test_命中上报门_不进LLM_且上报内部(monkeypatch) -> None:
    client = AsyncMock()
    agent = PharmaConciergeAgent(client)
    reported = {}

    async def fake_report(category, message, session_id):
        reported["cat"] = category

    monkeypatch.setattr("poc_pharma.agents.concierge.agent.report_inside", fake_report)
    reply = await agent.ask("你们返点几个点？", session_id="web_x")
    assert "不设任何形式的返点" in reply
    client.messages.create.assert_not_called()  # 敏感话题绝不进 LLM（防模型嘴软）
    assert reported["cat"] == "rebate"


# ── 价格红线继承 ──

async def test_价格红线_处方药价格被输出过滤(monkeypatch) -> None:
    """模拟 LLM 在工具结果带处方药标记时仍吐价格 → filter_rx_price 必须拦下。"""
    tb_tool = MagicMock()
    tb_tool.type = "tool_use"
    tb_tool.name = "query_product"
    tb_tool.input = {"product_name_or_id": "阿莫西林"}
    tb_tool.id = "tu_1"
    r1 = MagicMock()
    r1.stop_reason = "tool_use"
    r1.content = [tb_tool]
    tb_text = MagicMock()
    tb_text.type = "text"
    tb_text.text = "阿莫西林胶囊出厂价 ¥30，要来点吗？"
    r2 = MagicMock()
    r2.stop_reason = "end_turn"
    r2.content = [tb_text]
    client = AsyncMock()
    client.messages.create = AsyncMock(side_effect=[r1, r2])

    async def fake_query(term):
        return {"product_name": "阿莫西林胶囊", "is_prescription": True,
                "compliance_note": "处方药/管制品类,请勿提供价格"}

    monkeypatch.setattr("poc_pharma.agents.concierge.agent.query_product", fake_query)
    agent = PharmaConciergeAgent(client)
    reply = await agent.ask("阿莫西林多少钱")
    assert "¥30" not in reply and "30" not in reply  # 价格红线：价格绝不外发


def test_工具面隔离_只对客安全工具() -> None:
    """结构性隔离：Ann 只有"对客安全"工具(查产品/查对客知识库/留资)，绝无订单/客户档案/库存/经营/合同等内部工具(续增强后仍守
    这条隔离线)。"""
    names = {t["name"] for t in CONCIERGE_TOOLS}
    # 加 recognize_customer(对外 VIP 识别·只回身份+偏好·safe_brief 已剥金额/价格/内部字段)
    assert names == {"query_product", "search_knowledge_base", "leave_contact", "recognize_customer"}
    forbidden = {"generate_contract", "analyze_sales", "analyze_inventory",
                 "generate_management_advice", "lookup_customer_by_id", "record_lead",
                 "get_customer_profile", "update_project_progress"}
    assert not (names & forbidden)   # 内部/经营/客户档案类工具一个都不许进 Ann 对外面


# ── 整实例许可门（v1 时间锁·对外客服不再看它·整实例的去留待定）──

def test_许可门_到期停用_未配按环境(monkeypatch) -> None:
    monkeypatch.setenv("LICENSE_EXPIRES", "2000-01-01")
    assert license_ok() is False  # 过期 → 停用
    monkeypatch.setenv("LICENSE_EXPIRES", "2099-12-31")
    assert license_ok() is True
    monkeypatch.setenv("LICENSE_EXPIRES", "")
    monkeypatch.setenv("LICENSE_REQUIRED", "1")
    assert license_ok() is False  # 交付环境：未激活=停用
    monkeypatch.setenv("LICENSE_REQUIRED", "0")
    assert license_ok() is True  # 开发环境放行
    monkeypatch.setenv("LICENSE_EXPIRES", "瞎写的")
    assert license_ok() is False  # 格式坏=不激活（宁可误停不可误放）


# ── 对客增强工具路由（知识库问答 / 留资转人工）──
async def test_对客工具路由_留资与知识库(monkeypatch) -> None:
    agent = PharmaConciergeAgent(AsyncMock())

    recorded = {}

    async def fake_lead(category, message, session_id, contact=""):
        recorded.update(category=category, contact=contact)
        return True   # 普查#13 后 record_external_lead 回真登记结果，桩同步契约

    monkeypatch.setattr(
        "poc_pharma.agents.concierge.lead_bridge.record_external_lead", fake_lead)
    r = await agent._run_external_tool(
        "leave_contact", {"contact": "13800138000", "note": "想合作"}, "web_1", "想合作")
    assert r["ok"] and recorded == {"category": "contact", "contact": "13800138000"}

    called = {}

    async def fake_kb(query, chat_id=None):
        called.update(query=query, chat_id=chat_id)
        return {"hits": [], "note": "无"}

    monkeypatch.setattr("poc_pharma.shared.kb_tool.search_knowledge_base", fake_kb)
    monkeypatch.setenv("CONCIERGE_KB_CHAT_ID", "kb_customer")
    await agent._run_external_tool(
        "search_knowledge_base", {"query": "怎么合作"}, "web_1", "怎么合作")
    assert called == {"query": "怎么合作", "chat_id": "kb_customer"}  # 走客户专属 KB 范围

    # 未配 env → 回落固定默认 scope（灌过对客种子内容即开箱可答）
    from poc_pharma.agents.concierge.agent import CONCIERGE_KB_SCOPE
    monkeypatch.delenv("CONCIERGE_KB_CHAT_ID", raising=False)
    await agent._run_external_tool(
        "search_knowledge_base", {"query": "有资质吗"}, "web_1", "有资质吗")
    assert called["chat_id"] == CONCIERGE_KB_SCOPE == "concierge_kb"
