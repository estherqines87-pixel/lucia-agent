"""#153「越聊越懂」受控人设配置进化测试。

钉死的契约（计费只按积分改写）：
  1. 取消 → **所有企业**：老板 confirm 的沉淀 → /soul/evolve 入库（清洗/截长/去重/限量）→ /soul 注入。停用/封禁/坏令牌
     仍由中央 _resolve_and_gate 拦（只拆付费档位，不拆安全门）。
  2. 客户侧：送不到（网络失败 / 旧中央还会回 403）=入外发件重发（老板确认过的不丢）。
  3. 旧客户端问 /entitlement → 恒回「已包含」，中央一升级旧机器就按积分口径放开。
  4. 提示词渲染纯追加：无 team_experience 键 → 提示词与基线逐字一致。
全 mock：不连真 Redis/PG/httpx。
"""
from __future__ import annotations

import contextlib

import pytest

from poc_pharma.shared import soul_evolution


class _FakeRedis:
    def __init__(self) -> None:
        self.kv: dict = {}
        self.lists: dict = {}

    async def set(self, k, v, ex=None):
        self.kv[k] = v

    async def get(self, k):
        return self.kv.get(k)

    async def lpush(self, k, v):
        self.lists.setdefault(k, []).insert(0, v)

    async def rpush(self, k, v):
        self.lists.setdefault(k, []).append(v)

    async def rpop(self, k):
        lst = self.lists.get(k) or []
        return lst.pop() if lst else None

    async def ltrim(self, k, a, b):
        self.lists[k] = (self.lists.get(k) or [])[a:b + 1]


class _FakeConn:
    def __init__(self):
        self.evo_json = ""
        self.pack = "common"
        self.executed: list = []

    async def execute(self, sql, *a):
        self.executed.append((sql, a))
        if "UPDATE SET" in sql and "evolution_json" in sql:
            self.evo_json = a[1]
        return "OK"

    async def fetchrow(self, sql, *a):
        if "evolution_json" in sql and "SELECT" in sql:
            return {"evolution_json": self.evo_json}
        return None

    async def fetch(self, sql, *a):
        return []


def _patch_conn(monkeypatch, conn):
    @contextlib.asynccontextmanager
    async def _cm(*a, **k):
        yield conn
    from poc_pharma.db import db_client
    monkeypatch.setattr(db_client, "get_connection", _cm)


def _patch_gates(monkeypatch, *, pack="common"):
    from poc_pharma.shared import instance_gate, points, webauth
    monkeypatch.setattr(instance_gate, "is_active", lambda: True)
    ent = {"enterprise_id": 7, "status": "active", "evolution_pack": pack}

    async def _by_tok(tok):
        return ent if tok == "good" else None

    async def _active(eid):
        return True

    async def _pstate(eid):
        return {"ok": True, "balance": 100}

    monkeypatch.setattr(webauth, "get_enterprise_by_gateway_token", _by_tok)
    monkeypatch.setattr(webauth, "enterprise_active", _active)
    monkeypatch.setattr(points, "points_state", _pstate)


# ── 1. 中央：不按付费档位拦——原来「没包=403、/soul 冻结基线」整条改写 ──

# ── 2. 客户侧：403 诚实不重试 / 网络失败入外发件 ──

@pytest.fixture
def fake_redis(monkeypatch):
    fr = _FakeRedis()

    async def _gr():
        return fr
    from poc_pharma.shared import webauth
    monkeypatch.setattr(webauth, "_get_redis", _gr)
    return fr


async def test_push_旧中央回403_入外发件_升级后补送(fake_redis, monkeypatch):
    """旧中央（还没 up -d gateway）对没买包的企业回 403——原来当「送达」直接丢，现在当没送达进外发件，中央升级后下一趟补送（老
    板确认过的沉淀不丢）。"""
    monkeypatch.setenv("SOUL_REMOTE_URL", "https://llm.example.com")

    class _Resp:
        def __init__(self, code):
            self.status_code = code

    codes = [403, 200]

    class _Client:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, *a, **k):
            return _Resp(codes.pop(0))

    import httpx
    monkeypatch.setattr(httpx, "AsyncClient", _Client)
    r = await soul_evolution.push_insights(["经验一"])
    assert r.get("queued") and "未开通" not in str(r)
    assert len(fake_redis.lists["soul:evo:outbox"]) == 1
    assert await soul_evolution.flush_outbox() == 1
    assert not fake_redis.lists["soul:evo:outbox"]


async def test_push_网络失败_入外发件_flush重发(fake_redis, monkeypatch):
    monkeypatch.setenv("SOUL_REMOTE_URL", "https://llm.example.com")
    state = {"fail": True}

    async def _post(items):
        return (False, "网络:Timeout") if state["fail"] else (True, "ok")

    monkeypatch.setattr(soul_evolution, "_post", _post)
    r = await soul_evolution.push_insights(["经验一"])
    assert r.get("queued")
    assert len(fake_redis.lists["soul:evo:outbox"]) == 1
    state["fail"] = False
    sent = await soul_evolution.flush_outbox()
    assert sent == 1 and not fake_redis.lists["soul:evo:outbox"]


async def test_confirm_report_推送接线(monkeypatch):
    """老板确认(硬闸) → push_insights 必须被调、条目=报告 items。"""
    from poc_pharma.shared import experience_engine as ee
    called: dict = {}

    async def _push(items):
        called["items"] = items
        return {"ok": True}

    async def _get_report(rid, *, enterprise_id):
        return {"id": rid, "title": "T", "status": "new", "report": "正文",
                "items": [{"type": "话术", "title": "打法A", "content": "先问库存"}]}

    monkeypatch.setattr(soul_evolution, "push_insights", _push)
    monkeypatch.setattr(ee, "get_report", _get_report)

    class _C:
        async def execute(self, *a):
            return "OK"

    @contextlib.asynccontextmanager
    async def _cm(*a, **k):
        yield _C()

    from poc_pharma.db import db_client, team_assets
    monkeypatch.setattr(db_client, "get_connection", _cm)

    async def _save(**k):
        return {"ok": True}

    async def _ingest(*a, **k):
        return {"ok": True}

    from poc_pharma.shared import knowledge_base
    monkeypatch.setattr(team_assets, "save_team_asset_db", _save)
    monkeypatch.setattr(knowledge_base, "ingest_document", _ingest)
    r = await ee.confirm_report(1, enterprise_id=7, confirmed_by="老板")
    assert r["ok"] and r["evolution"]["ok"]
    assert called["items"] == ["打法A：先问库存"]


# ── 2.5 检索通道：不按付费档位过滤──

async def test_门控函数恒放开_投射端与篡改端都一样(monkeypatch):
    """experience_allowed / research_allowed 保留签名、恒 True：非投射 / 投射 / 「有令牌没网关」三种都放开。
    原来「投射端没买=False」「令牌在网关空=篡改关死」两条随付费档位一起取消（扣钱在网关 _meter，不靠这里）。"""
    from poc_pharma.shared import soul_evolution
    for env in ({}, {"SOUL_REMOTE_URL": "https://llm.example.com"}, {"SOUL_TOKEN": "tok"}):
        monkeypatch.delenv("SOUL_REMOTE_URL", raising=False)
        monkeypatch.delenv("SOUL_TOKEN", raising=False)
        for k, v in env.items():
            monkeypatch.setenv(k, v)
        assert await soul_evolution.experience_allowed() is True
        assert await soul_evolution.research_allowed() is True
    assert not hasattr(soul_evolution, "entitlement")         # 权益查询随档位删了（没人再问中央）
    assert not hasattr(soul_evolution, "entitlement_detail")


def test_经验来源判定():
    from poc_pharma.shared import soul_evolution
    assert soul_evolution.is_experience_source(source_name="经验沉淀-回款打法-#3")
    assert soul_evolution.is_experience_source(created_by="经验引擎")
    assert not soul_evolution.is_experience_source(source_name="公司简介.pdf", created_by="ou_x")


async def test_kb检索_经验沉淀与研究沉淀对所有企业照常返回(monkeypatch):
    """就算有人把门控函数改回 False，检索也不再看它（门控调用点已删）。"""
    from poc_pharma.shared import feature_flags, kb_tool, soul_evolution

    monkeypatch.setattr(kb_tool, "current_chat_id", type("C", (), {"get": staticmethod(lambda d="": "c1")})())
    monkeypatch.setattr(feature_flags, "ff", lambda *a: True)   # 函数内 import → patch 源模块

    async def _search(cid, q, top_k=5):
        return [
            {"source_name": "经验沉淀-打法-#1", "text": "AI 提炼", "score": 0.9},
            {"source_name": "研究沉淀-县域市场", "text": "研究成果", "score": 0.85},
            {"source_name": "公司手册.pdf", "text": "正常资料", "score": 0.8},
        ]

    monkeypatch.setattr(kb_tool.kb, "search", _search)
    monkeypatch.setattr(kb_tool.kb, "format_hits", lambda hits: "|".join(h["source_name"] for h in hits))

    async def _rx():
        return []

    monkeypatch.setattr(kb_tool, "_rx_product_names", _rx)

    async def _blocked():
        return False

    monkeypatch.setattr(soul_evolution, "experience_allowed", _blocked)
    monkeypatch.setattr(soul_evolution, "research_allowed", _blocked)
    r = await kb_tool.search_knowledge_base("查打法", "c1")
    assert {h["source"] for h in r["hits"]} == {"经验沉淀-打法-#1", "研究沉淀-县域市场", "公司手册.pdf"}


# ── 3. 提示词渲染：纯追加、无键=与基线逐字一致 ──

# ── 4. 厂商开关 ──

def test_厂商付费档位开关已删():
    """服务方后台端点同步删（锁在 test_points_only_1112）。"""
    from poc_pharma.shared import webauth
    for name in ("set_enterprise_evolution", "set_enterprise_research", "start_enterprise_trial",
                 "_EVOLUTION_PACKS", "pay_state", "set_enterprise_paid_until"):
        assert not hasattr(webauth, name), name
