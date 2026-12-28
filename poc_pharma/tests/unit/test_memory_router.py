"""13 层记忆路由 + 看门狗 + L12 遗忘召回 测试。

锁死四条契约：① FF 默认关=零变化；② 看门狗策略(对外隔离/治理层角色门/按需选层)；
③ 价格红线正交(层内容注入前过 filter_rx_price)；④ L12 冷库存前过价格红线 + 关键词召回；⑤ fail-open。
"""
from __future__ import annotations

import pytest

from poc_pharma.shared import memory_router as mr


@pytest.fixture(autouse=True)
def _reset(monkeypatch):
    """每测重置源注册表 + 冷库 + 后端 + wiring 标记 + 关 FF（避免跨测污染）。"""
    mr._SOURCES.clear()
    mr._ARCHIVE.clear()
    mr._archive_put = None
    mr._archive_get = None
    mr._DEFAULTS_WIRED = False
    mr._MEM.set("")
    monkeypatch.delenv("FF_MEMORY_ROUTER", raising=False)
    yield
    mr._SOURCES.clear()
    mr._ARCHIVE.clear()
    mr._DEFAULTS_WIRED = False
    mr._MEM.set("")


def _src(text):
    async def _fn(_scope, _query=""):
        return text
    return _fn


def _fake_conn_cm(rows):
    """假 DB 连接上下文管理器（供 L3/L11 等直查 audit_log 的适配器测试）。"""
    class _Conn:
        async def fetch(self, _sql, *_a):
            return rows

        async def fetchrow(self, _sql, *_a):
            return None

        async def execute(self, *_a, **_k):
            return None

    class _CM:
        async def __aenter__(self):
            return _Conn()

        async def __aexit__(self, *_a):
            return False

    return lambda: _CM()


# ───────────────────────── ① FF 默认关 = 零变化 ─────────────────────────
async def test_ff_off_returns_empty(monkeypatch):
    mr.register_source("org_shared", _src("公司是示例药业"))
    scope = mr.resolve_scope(chat_id="dash:1:u1")
    assert await mr.assemble("sales", scope, intent="chat") == ""   # FF 未开 → 空串


async def test_ff_on_assembles(monkeypatch):
    monkeypatch.setenv("FF_MEMORY_ROUTER", "1")
    mr.register_source("chat_memory", _src("最近聊了报价"))
    scope = mr.resolve_scope(chat_id="c1")
    out = await mr.assemble("sales", scope, intent="chat")   # chat→L0(working·空)/L1(chat_memory)
    assert "最近聊了报价" in out
    assert "【会话短期】" in out


# ───────────────────────── ② 看门狗策略 ─────────────────────────
def test_concierge_physical_isolation():
    """对外客服(Ann)绝不可读任何内部/隐私/治理层——物理隔离。"""
    scope = mr.resolve_scope(chat_id="c1")
    for lid in ["L1", "L3", "L4", "L5", "L6", "L9", "L10", "L11", "L12"]:
        assert mr.allowed("concierge", lid, scope) is False, lid
    assert mr.allowed("concierge", "L7", scope) is True    # 只公开组织信息
    assert mr.allowed("concierge", "L8", scope) is True    # + 对客知识库


def test_governance_role_gate():
    """治理层(L11)只有 boss/manager 能读；销售不能;经营也需带对角色。"""
    boss = mr.resolve_scope(chat_id="c1", role="boss")
    sales_role = mr.resolve_scope(chat_id="c1", role="sales")
    none_role = mr.resolve_scope(chat_id="c1")
    assert mr.allowed("cockpit", "L11", boss) is True
    assert mr.allowed("cockpit", "L11", none_role) is False    # 空角色→拒
    assert mr.allowed("sales", "L11", sales_role) is False     # 销售根本没 L11 权


async def test_guard_logs_denial(monkeypatch):
    """越界请求 → guard 返回 False 且尝试留痕(留痕失败也不抛)。"""
    seen = {}
    import poc_pharma.shared.observability as obs
    monkeypatch.setattr(obs, "log_decision", lambda ev, **f: seen.update({"ev": ev, **f}))
    scope = mr.resolve_scope(chat_id="c1")
    assert mr.guard("concierge", "L11", scope) is False
    assert seen.get("ev") == "MEMORY_LAYER_DENIED"
    assert seen.get("layer") == "L11"


def test_select_layers_by_intent():
    """按需选层 = 意图候选 ∩ Agent 允许层。"""
    scope = mr.resolve_scope(chat_id="c1")
    # sales 报价：客户+组织+知识库+召回+发起人画像
    assert set(mr.select_layers("sales", "quote", scope)) == {"L5", "L7", "L8", "L12", "L4"}
    # concierge 报价：只剩 L7/L8（其余被隔离过滤掉）
    assert set(mr.select_layers("concierge", "quote", scope)) == {"L7", "L8"}
    # 经营(boss)：组织+经验+蒸馏+审计+项目；治理层 L11 需 boss/manager 才入选
    boss = mr.resolve_scope(chat_id="c1", role="boss")
    assert set(mr.select_layers("cockpit", "biz", boss)) == {"L7", "L9", "L10", "L11", "L6"}
    # 无角色时经营意图 L11 被角色门挡在选层外
    assert set(mr.select_layers("cockpit", "biz", scope)) == {"L7", "L9", "L10", "L6"}
    # 闲聊只近期，省 token
    assert set(mr.select_layers("sales", "chat", scope)) == {"L0", "L1"}


# ───────────────────────── ③ 价格红线正交 ─────────────────────────
async def test_menmen_orthogonal_in_assemble(monkeypatch):
    """某层内容自含 Rx 标记 + 价 → 组装时被 filter_rx_price 抹掉。"""
    monkeypatch.setenv("FF_MEMORY_ROUTER", "1")
    leaked = "客户问阿莫西林 is_prescription 出厂价：¥50 一盒"
    mr.register_source("org_shared", _src(leaked))
    scope = mr.resolve_scope(chat_id="c1")
    out = await mr.assemble("sales", scope, intent="kb")   # kb→L8/L7(L7=org_shared)
    assert "¥50" not in out and "50" not in out
    assert "处方药" in out or "合规" in out   # 换成价格红线安全话术


async def test_otc_price_not_touched(monkeypatch):
    """OTC 价(无 Rx 标记)不误伤——价格红线只认结构化标记。"""
    monkeypatch.setenv("FF_MEMORY_ROUTER", "1")
    mr.register_source("org_shared", _src("维C 10 元一瓶，常备款"))
    scope = mr.resolve_scope(chat_id="c1")
    out = await mr.assemble("sales", scope, intent="kb")
    assert "10 元" in out   # OTC 价保留


# ───────────────────────── ④ L12 遗忘分区 ─────────────────────────
async def test_archive_recall_roundtrip():
    scope = mr.resolve_scope(chat_id="c1")
    await mr.archive(scope, "上次张总说过要复购维生素礼盒 200 套")
    await mr.archive(scope, "李经理关注的是配送时效")
    await mr.archive(scope, "完全无关的一条内容 foobar")
    hits = await mr.recall(scope, "维生素礼盒复购多少套", k=2)
    assert any("复购" in h and "礼盒" in h for h in hits)
    assert all("foobar" not in h for h in hits)   # 不相关的不召回


async def test_archive_filters_rx_price():
    """搬进冷库前也过价格红线（自含标记+价→抹）。"""
    scope = mr.resolve_scope(chat_id="c1")
    await mr.archive(scope, "阿莫西林 is_prescription 协议价：¥38")
    stored = [x["t"] for x in mr._ARCHIVE.get(f"{scope.enterprise_id}:{scope.chat_id}", [])]
    assert stored and "¥38" not in stored[0] and "38" not in stored[0]


async def test_archive_partition_isolation():
    """跨分区(不同 chat)不串召回。"""
    a = mr.resolve_scope(chat_id="dash:1:ua")
    b = mr.resolve_scope(chat_id="dash:2:ub")
    await mr.archive(a, "企业A的机密：客户名单")
    assert await mr.recall(b, "客户名单", k=3) == []   # B 召回不到 A 的冷库


async def test_recall_empty_query():
    scope = mr.resolve_scope(chat_id="c1")
    await mr.archive(scope, "随便一条")
    assert await mr.recall(scope, "", k=3) == []


async def test_redis_archive_backend(monkeypatch):
    """L12 换 Redis 后端：archive→lpush、recall→lrange（跨容器共享）。"""
    store: dict[str, list[str]] = {}

    class _R:
        async def lpush(self, k, v):
            store.setdefault(k, []).insert(0, v)

        async def ltrim(self, k, a, b):
            store[k] = store.get(k, [])[a:b + 1]

        async def expire(self, k, t):
            return None

        async def lrange(self, k, a, b):
            return store.get(k, [])[a:b + 1 if b >= 0 else None]

    async def _fake_redis():
        return _R()

    monkeypatch.setattr(mr, "_get_archive_redis", _fake_redis)
    mr.wire_redis_archive()
    assert mr._archive_put is mr._redis_archive_put
    scope = mr.resolve_scope(chat_id="c9")
    await mr.archive(scope, "客户偏好季度结算周期")
    hits = await mr.recall(scope, "结算周期", k=3)
    assert hits and "季度结算" in hits[0]
    assert store.get("mem_archive:None:c9")           # 真落到 Redis 键（跨容器共享）


async def test_archive_overflow_ff_gated(monkeypatch):
    """溢出钩子：FF 关不动；FF 开则搬冷库。"""
    scope = mr.resolve_scope(chat_id="c1")
    monkeypatch.setenv("FF_MEMORY_ROUTER", "0")            # 默认已开，显式关测旧行为
    await mr.archive_overflow("c1", "老对话内容")          # FF 关
    assert await mr.recall(scope, "老对话", k=3) == []
    monkeypatch.setenv("FF_MEMORY_ROUTER", "1")
    await mr.archive_overflow("c1", "老对话内容要记住")     # FF 开
    assert await mr.recall(scope, "老对话", k=3)


# ───────────────────────── ⑤ fail-open ─────────────────────────
async def test_layer_source_raises_is_skipped(monkeypatch):
    """单层取数抛异常 → 跳过该层，其余照常，绝不冒泡。"""
    monkeypatch.setenv("FF_MEMORY_ROUTER", "1")

    async def _boom(_scope):
        raise RuntimeError("db down")

    mr.register_source("chat_memory", _boom)              # L1 炸
    mr.register_source("session_topics", _src("摘要还在"))  # L2 好
    scope = mr.resolve_scope(chat_id="c1")
    out = await mr.assemble("sales", scope, intent="default")   # default→L0/L1/L2/L12
    assert "摘要还在" in out            # 好的层照常出
    # 没有异常抛出 = fail-open


async def test_resolve_scope_derives_enterprise():
    """dash:{eid}:{uid} 派生可信 enterprise_id；飞书原生 chat_id → None(本库全量)。"""
    assert mr.resolve_scope(chat_id="dash:7:u9").enterprise_id == 7
    assert mr.resolve_scope(chat_id="oc_abc123").enterprise_id is None


# ───────────────────── 接入真子系统（增量 wiring）─────────────────────
async def test_wire_default_sources_chat_memory(monkeypatch):
    """wire_default_sources 接上 chat_memory：L1 会话短期出真历史（按 agent+chat_id）。"""
    monkeypatch.setenv("FF_MEMORY_ROUTER", "1")
    seen = {}

    async def _fake_history(agent, chat_id):
        seen["agent"], seen["chat_id"] = agent, chat_id
        return [{"role": "user", "content": "维C多少钱"},
                {"role": "assistant", "content": "维C 10 元一瓶"}]

    import poc_pharma.shared.chat_memory as cm
    monkeypatch.setattr(cm, "get_history", _fake_history)
    mr.wire_default_sources()
    out = await mr.assemble("sales", mr.resolve_scope(chat_id="c9"), intent="chat")
    assert "维C" in out and "【会话短期】" in out
    assert seen == {"agent": "sales", "chat_id": "c9"}   # 按发起 agent + chat_id 分键


def test_wire_default_sources_idempotent():
    mr.wire_default_sources()
    n = len(mr._SOURCES)
    mr.wire_default_sources()          # 再调不重复注册
    assert len(mr._SOURCES) == n
    assert "chat_memory" in mr._SOURCES and "digest" in mr._SOURCES
    for s in ("customer_profile", "org_shared", "kb"):   # 也接上了
        assert s in mr._SOURCES


async def test_wire_customer_l5(monkeypatch):
    """L5 客户记忆 ← customer_profile（按 customer_id 取画像·无价格字段）。"""
    monkeypatch.setenv("FF_MEMORY_ROUTER", "1")

    async def _fake_load(name):
        return {"customer_name": name, "institution_type": "连锁药店",
                "cooperation_stage": "试单", "pain_points": "账期紧"}

    import poc_pharma.db.customer_profile as cp
    monkeypatch.setattr(cp, "load_profile", _fake_load)
    mr.wire_default_sources()
    scope = mr.resolve_scope(chat_id="c1")
    scope.customer_id = "示例连锁药店B"
    out = await mr.assemble("sales", scope, intent="quote")   # quote→L5/L7/L8/L12
    assert "示例连锁药店B" in out and "连锁药店" in out and "【客户记忆】" in out


async def test_wire_kb_l8_menmen_marker(monkeypatch):
    """L8 价格红线关键：KB 命中片带 Rx 标记(在 dict) → 抹价；OTC(无标记) → 保留。"""
    monkeypatch.setenv("FF_MEMORY_ROUTER", "1")

    async def _rx_hit(query, chat_id=None):
        return {"formatted": "阿莫西林胶囊 出厂价：¥50 一盒", "is_prescription": True,
                "compliance_note": "x"}

    import poc_pharma.shared.kb_tool as kbt
    monkeypatch.setattr(kbt, "search_knowledge_base", _rx_hit)
    mr.wire_default_sources()
    out = await mr.assemble("sales", mr.resolve_scope(chat_id="c1"), intent="kb", query="阿莫西林")
    assert "¥50" not in out and "50" not in out          # Rx 价被抹
    assert "处方药" in out or "合规" in out

    async def _otc_hit(query, chat_id=None):
        return {"formatted": "维C泡腾片 零售 10 元，常备款"}   # 无 Rx 标记

    monkeypatch.setattr(kbt, "search_knowledge_base", _otc_hit)
    out2 = await mr.assemble("sales", mr.resolve_scope(chat_id="c1"), intent="kb", query="维C")
    assert "10 元" in out2                                # OTC 价保留


async def test_wire_org_l7_product_facts(monkeypatch):
    """L7 组织共享 ← product_knowledge：query 提到的产品出官方事实。"""
    monkeypatch.setenv("FF_MEMORY_ROUTER", "1")
    import poc_pharma.jinnang.product_knowledge as pk
    import poc_pharma.shared.kb_tool as kbt
    monkeypatch.setattr(pk, "_load_all", lambda: {"布洛芬": {"x": 1}})
    monkeypatch.setattr(pk, "get_product_knowledge", lambda n, external=True: {"name": n})
    monkeypatch.setattr(pk, "render_facts_block", lambda e: f"{e['name']}：解热镇痛，OTC")

    async def _no_kb(q, chat_id=None):
        return {}
    monkeypatch.setattr(kbt, "search_knowledge_base", _no_kb)   # kb 意图也含 L8：stub 掉真检索
    mr.wire_default_sources()
    out = await mr.assemble("sales", mr.resolve_scope(chat_id="c1"), intent="kb", query="布洛芬能报价吗")
    assert "解热镇痛" in out and "【组织共享】" in out


async def test_concierge_kb_still_reads_but_not_customer(monkeypatch):
    """对外客服可读 L8 知识库（公开），但绝不读 L5 客户记忆（隔离）。"""
    monkeypatch.setenv("FF_MEMORY_ROUTER", "1")

    async def _kb(query, chat_id=None):
        return {"formatted": "公司配送时效 48 小时"}

    async def _cust(name):
        return {"customer_name": name, "pain_points": "机密痛点"}

    import poc_pharma.db.customer_profile as cp
    import poc_pharma.shared.kb_tool as kbt
    monkeypatch.setattr(kbt, "search_knowledge_base", _kb)
    monkeypatch.setattr(cp, "load_profile", _cust)
    mr.wire_default_sources()
    scope = mr.resolve_scope(chat_id="c1")
    scope.customer_id = "示例连锁药店B"
    out = await mr.assemble("concierge", scope, intent="quote", query="配送")
    assert "配送时效" in out           # 公开知识库可读
    assert "机密痛点" not in out        # 客户内部记忆读不到


async def test_wire_project_l6(monkeypatch):
    """L6 项目记忆 ← project_board.board_digest（biz 意图）。"""
    monkeypatch.setenv("FF_MEMORY_ROUTER", "1")

    async def _digest(limit=5):
        return "📋 项目进度：新品上市 进度 60%"

    import poc_pharma.feishu.project_board as pb
    monkeypatch.setattr(pb, "board_digest", _digest)
    mr.wire_default_sources()
    out = await mr.assemble("cockpit", mr.resolve_scope(chat_id="c1", role="boss"), intent="biz")
    assert "新品上市" in out and "【项目记忆】" in out


async def test_wire_experience_l9(monkeypatch):
    """说明见下方代码。"""
    monkeypatch.setenv("FF_MEMORY_ROUTER", "1")

    async def _reports(eid, limit=5):
        return [{"title": "大客户复购打法", "won_count": 8, "lost_count": 2, "status": "confirmed"}]

    import poc_pharma.feishu.project_board as pb
    import poc_pharma.shared.experience_engine as ee
    monkeypatch.setattr(ee, "list_reports", _reports)

    async def _no_board(limit=5):
        return ""
    monkeypatch.setattr(pb, "board_digest", _no_board)   # biz 也含 L6：stub 掉真 feishu 调用
    mr.wire_default_sources()
    out = await mr.assemble("cockpit", mr.resolve_scope(chat_id="c1", role="boss"), intent="biz")
    assert "大客户复购打法" in out and "【经验教训】" in out


async def test_wire_employee_profile_l4(monkeypatch):
    """L4 员工画像 ← rbac 角色/展示名（default 意图·按 operator）。"""
    monkeypatch.setenv("FF_MEMORY_ROUTER", "1")
    import poc_pharma.shared.rbac as rbac
    monkeypatch.setattr(rbac, "name_of", lambda oid: "Aria")
    monkeypatch.setattr(rbac, "role_of", lambda oid: "sales")
    mr.wire_default_sources()
    scope = mr.resolve_scope(chat_id="c1", operator="ou_wang")
    out = await mr.assemble("sales", scope, intent="default")
    assert "Aria" in out and "sales" in out and "【员工画像】" in out


async def test_wire_employee_recent_l3(monkeypatch):
    """L3 员工近期 ← audit_log 按 operator 聚合近 7 天活动（元数据）。"""
    monkeypatch.setenv("FF_MEMORY_ROUTER", "1")
    import poc_pharma.db.db_client as dbc
    monkeypatch.setattr(dbc, "get_connection", _fake_conn_cm(
        [{"event": "route_to_sales", "cnt": 3}, {"event": "rx_price_filtered", "cnt": 1}]))
    mr.wire_default_sources()
    scope = mr.resolve_scope(chat_id="c1", operator="ou_wang")
    out = await mr.assemble("sales", scope, intent="follow")   # follow 含 L3
    assert "你近期在做" in out and "转销售×3" in out and "【员工近期】" in out


async def test_wire_audit_l11(monkeypatch):
    """说明见下方代码。"""
    monkeypatch.setenv("FF_MEMORY_ROUTER", "1")
    import poc_pharma.db.db_client as dbc
    import poc_pharma.feishu.project_board as pb
    monkeypatch.setattr(dbc, "get_connection", _fake_conn_cm(
        [{"event": "rx_price_filtered", "cnt": 2}, {"event": "RBAC_DENIED", "cnt": 1}]))

    async def _no_board(limit=5):
        return ""
    monkeypatch.setattr(pb, "board_digest", _no_board)   # biz 含 L6：stub 掉真 feishu
    mr.wire_default_sources()
    out = await mr.assemble("cockpit", mr.resolve_scope(chat_id="c1", role="boss"), intent="biz")
    assert "合规/风控留痕" in out and "价格合规抹除×2" in out and "【审计合规】" in out


async def test_audit_l11_denied_without_boss(monkeypatch):
    """非 boss/manager → L11 被角色门挡在选层外，审计绝不注入。"""
    monkeypatch.setenv("FF_MEMORY_ROUTER", "1")
    import poc_pharma.db.db_client as dbc
    import poc_pharma.feishu.project_board as pb
    monkeypatch.setattr(dbc, "get_connection", _fake_conn_cm([{"event": "rx_price_filtered", "cnt": 9}]))

    async def _no_board(limit=5):
        return ""
    monkeypatch.setattr(pb, "board_digest", _no_board)
    mr.wire_default_sources()
    out = await mr.assemble("cockpit", mr.resolve_scope(chat_id="c1"), intent="biz")   # 无 role
    assert "审计合规" not in out and "价格合规抹除" not in out


# ───────────────────── 上线接缝：prime → context_block → cached_system ─────────────────────
async def test_prime_and_context_block(monkeypatch):
    """prime 预取塞 contextvar：L1 会话短期每轮都在变 → turn_block（本轮用户消息末尾），常驻块里没有它。"""
    monkeypatch.setenv("FF_MEMORY_ROUTER", "1")

    async def _h(_a, _c):
        return [{"role": "user", "content": "上午问了报价"}]

    import poc_pharma.shared.chat_memory as cm
    monkeypatch.setattr(cm, "get_history", _h)
    await mr.prime("sales", "c1", query="报价", intent="chat")   # chat→L1 真 chat_memory(mock)
    blk = mr.turn_block()
    assert blk and "上午问了报价" in blk[0]["text"] and "分层记忆" in blk[0]["text"]
    assert mr.context_block() == []


async def test_prime_ff_off_no_block(monkeypatch):
    """FF 关 → prime 不注入 → context_block 空（零变化）。"""
    import poc_pharma.shared.chat_memory as cm
    monkeypatch.setattr(cm, "get_history", lambda a, c: [{"role": "user", "content": "x"}])
    await mr.prime("sales", "c1", query="q", intent="chat")   # FF 未开
    assert mr.context_block() == []


async def test_prime_no_chat_id_preserves_parent(monkeypatch):
    """无 chat_id → 不动 contextvar（嵌套调用保父级记忆·同 memory_context）。"""
    monkeypatch.setenv("FF_MEMORY_ROUTER", "1")
    mr._MEM.set("父级已预取的记忆")
    await mr.prime("sales", None, query="q")
    assert mr._MEM.get() == "父级已预取的记忆"


async def test_cached_system_appends_router_block(monkeypatch):
    """分层记忆：第一块仍是原 system（不破前缀缓存）；每轮都在变的 L1 不进 system，进本轮用户消息末尾。"""
    monkeypatch.setenv("FF_MEMORY_ROUTER", "1")
    from poc_pharma.shared.llm_cache import cached_system, turn_request

    async def _h(_a, _c):
        return [{"role": "user", "content": "客户想复购"}]

    import poc_pharma.shared.chat_memory as cm
    monkeypatch.setattr(cm, "get_history", _h)
    await mr.prime("sales", "c1", query="复购", intent="chat")
    blocks = cached_system("你是销售助理 Aria")
    assert blocks[0]["text"] == "你是销售助理 Aria"          # 断点/前缀块不变
    assert blocks[0].get("cache_control", {}).get("type") == "ephemeral"
    joined = " ".join(str(b.get("text", "")) for b in blocks)
    assert "客户想复购" not in joined                      # 不在 system
    _sys, msgs = turn_request(blocks, [{"role": "user", "content": "复购怎么办"}])
    assert _sys == blocks and "客户想复购" in msgs[-1]["content"][-1]["text"]   # 分层记忆被追加在本轮消息末尾
